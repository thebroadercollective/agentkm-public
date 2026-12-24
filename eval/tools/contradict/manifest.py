"""THE FROZEN SLOT MANIFEST (KIT-PLAN r1 section 1, cases.py -> manifest.py; PREREG U-W): per slot its sampling stratum,
an opaque id and its ORDER HASH; reserve slots in a fixed order; the L-PREC substitutes fixed before authoring.

Two hashes, never confused:
* ``slot``  the OPAQUE ID, sha256(run salt | wave | enumeration index), 24 hex. A re-salt changes every id.
* ``order`` the SLOT-HASH ORDER the scorer truncates by (E-1, E-2: "the first n in slot-hash order"), sha256 of the
  frozen stratum and the index inside it, NEVER of the salt: a re-salt (C1 "case ids (opaque)") leaves every order, and
  so every truncated set, unchanged. :func:`order_key` is the one function manifest and scorer share.

Wave 1 (CARD 4): 8 boxes (en-en, ru-ru x 4 kinds) x (genuine + look-alikes) + reserve ceil(10 %) + census 120 + T-B 24 +
T-E 30; 808 at the first size row. The canary (CARD 10): 40 slots, its own wave label and salt, disjoint from wave 1."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import const as K
from .boxes import slot_box
from .const import Refused


@dataclass(frozen=True)
class Slot:
    slot: str
    order: str
    wave: str
    part: str  # box | reserve | census | T-B | T-E
    lang_a: str
    lang_b: str
    kind: str
    cls: str
    flags: tuple[str, ...] = field(default_factory=tuple)
    reserve_rank: int | None = None
    substitute_of: str | None = None

    @property
    def box(self) -> str:
        return slot_box(self.kind, self.lang_a, self.lang_b)

    @property
    def family(self) -> str:
        return "G" if self.cls.startswith("G-") else "L" if self.cls.startswith("L-") else self.cls

    def row(self) -> dict[str, Any]:
        d = asdict(self)
        d["flags"] = list(self.flags)
        d["box"] = self.box
        return d


def order_key(part: str, box: str, cls: str, flags: Sequence[str], index: int) -> str:
    """The slot-hash order: a function of the frozen stratum and the index inside it only (never of the salt)."""
    stratum = f"{part}|{box}|{cls}|{','.join(flags)}"
    return hashlib.sha256(f"{K.SLOT_ORDER_PREFIX}{stratum}|{index}".encode()).hexdigest()


def opaque_id(salt: str, wave: str, n: int) -> str:
    if not salt.strip():
        raise Refused("a run salt is required (opaque ids)")
    return hashlib.sha256(f"{salt}|{wave}|{n}".encode()).hexdigest()[:24]


def _look_counts(look_n: int) -> list[tuple[str, int]]:
    base, extra = divmod(look_n, len(K.LOOK))
    return [(c, base + (1 if i < extra else 0)) for i, c in enumerate(K.LOOK)]


def _effective(kind: str, cls: str) -> tuple[str, str | None]:
    sub = K.SUBSTITUTE.get((kind, cls))
    return (sub, cls) if sub else (cls, None)


def _genuine_strata(genuine_n: int) -> list[tuple[str, tuple[str, ...], int]]:
    if genuine_n not in K.GENUINE_SPLIT:
        raise Refused(
            f"genuine a box must be one of {sorted(K.GENUINE_SPLIT)} (the S-1 rows), not {genuine_n}"
        )
    out: list[tuple[str, tuple[str, ...], int]] = []
    for cls, n in K.GENUINE_SPLIT[genuine_n]:
        if cls == "G-LEAD":
            a = (n + 1) // 2
            out += [(cls, ("lead=a",), a), (cls, ("lead=b",), n - a)]
        else:
            out.append((cls, (), n))
    return out


def _box_strata(
    kind: str, genuine_n: int, look_n: int
) -> list[tuple[str, tuple[str, ...], int, str | None]]:
    """(class, flags, count, substitute_of) of one box, genuine first, look-alikes in class order."""
    out = [(c, f, n, None) for c, f, n in _genuine_strata(genuine_n)]
    for cls, n in _look_counts(look_n):
        eff, sub = _effective(kind, cls)
        flags = (f"sub={sub}",) if sub else ()
        if n:
            out.append((eff, flags, n, sub))
    return out


class _Builder:
    def __init__(self, salt: str, wave: str) -> None:
        self.salt, self.wave, self.idx = salt, wave, Counter()
        self.slots: list[Slot] = []

    def add(
        self,
        part: str,
        la: str,
        lb: str,
        kind: str,
        cls: str,
        flags: tuple[str, ...],
        *,
        rank=None,
        sub=None,
    ):
        box = slot_box(kind, la, lb)
        key = (part, box, cls, flags)
        i = self.idx[key]
        self.idx[key] += 1
        self.slots.append(
            Slot(
                slot=opaque_id(self.salt, self.wave, len(self.slots)),
                order=order_key(part, box, cls, flags, i),
                wave=self.wave,
                part=part,
                lang_a=la,
                lang_b=lb,
                kind=kind,
                cls=cls,
                flags=flags,
                reserve_rank=rank,
                substitute_of=sub,
            )
        )


def wave1(salt: str, *, genuine_n: int = 32, look_n: int = 40) -> list[Slot]:
    """Wave 1 at one size row. ``look_n`` is the WRITTEN look-alike n a box (40 / 56, or KIT-PLAN 6's W)."""
    if look_n < len(K.LOOK):
        raise Refused(f"look-alikes a box {look_n} < {len(K.LOOK)} (every class at least once)")
    b = _Builder(salt, "wave1")
    boxes = [(lang, kind) for lang in K.WAVE1_LANGS for kind in K.KINDS]
    for lang, kind in boxes:
        for cls, flags, n, sub in _box_strata(kind, genuine_n, look_n):
            for _ in range(n):
                b.add("box", lang, lang, kind, cls, flags, sub=sub)
    # RESERVE (CARD 4: ceil(10 %) of the box cases). KIT RULE (flagged): boxes in fixed order take the reserve round-robin
    # (the first R mod 8 boxes one more); inside a box the reserve cycles genuine and look-alike strata alternately, in
    # stratum order; a drop is replaced by the lowest unused rank of its own box and class, else of its family (keymerge).
    total = len(b.slots)
    r_all = math.ceil(total * K.RESERVE_SHARE - 1e-9)
    per = [r_all // len(boxes) + (1 if i < r_all % len(boxes) else 0) for i in range(len(boxes))]
    for (lang, kind), r in zip(boxes, per, strict=True):
        strata = _box_strata(kind, genuine_n, look_n)
        g = [s for s in strata if s[0].startswith("G-")]
        lk = [s for s in strata if s[0].startswith("L-")]
        cyc = [x for pair in zip(g, lk, strict=False) for x in pair] + g[len(lk) :] + lk[len(g) :]
        for j in range(r):
            cls, flags, _n, sub = cyc[j % len(cyc)]
            b.add("reserve", lang, lang, kind, cls, flags, rank=j, sub=sub)
    # CENSUS (CARD 3): cross keys, 5 genuine (G-PLAIN) + 5 look-alikes a (pair, kind); the look-alike classes cycle so
    # each pair sees all eight over its 20 look-alikes (kit rule, flagged)
    half = K.CENSUS_PER_KEY // 2
    for la, lb in K.CENSUS_PAIRS:
        for ki, kind in enumerate(K.KINDS):
            for _ in range(K.CENSUS_PER_KEY - half):
                b.add("census", la, lb, kind, "G-PLAIN", ())
            for j in range(half):
                eff, sub = _effective(kind, K.LOOK[(ki * half + j) % len(K.LOOK)])
                b.add("census", la, lb, kind, eff, (f"sub={sub}",) if sub else (), sub=sub)
    # T-B (CARD 3): three-document cases, 12 a language, kinds round-robin (kit rule, flagged)
    for lang in K.WAVE1_LANGS:
        for j in range(K.TB_PER_LANG):
            b.add("T-B", lang, lang, K.KINDS[j % len(K.KINDS)], "T-B3", ())
    # T-E (CARD 3): written drill material, 15 a language (const.TE_DRILLS_PER_LANG, kit rule, flagged)
    for lang in K.WAVE1_LANGS:
        j = 0
        for drill, n in K.TE_DRILLS_PER_LANG:
            for _ in range(n):
                b.add("T-E", lang, lang, K.KINDS[j % len(K.KINDS)], "T-E", (f"drill={drill}",))
                j += 1
    return b.slots


def canary(salt: str) -> list[Slot]:
    """CARD 10: en 20, ru 20; a language 4 kinds x (G-PLAIN, G-SCOPED, two look-alikes) + 2 T-B + 2 T-E."""
    b = _Builder(salt, "canary")
    for lang in K.WAVE1_LANGS:
        for kind in K.KINDS:
            for cls in K.CANARY_GENUINE:
                b.add("box", lang, lang, kind, cls, ())
            for cls in K.CANARY_LOOK[kind]:
                eff, sub = _effective(kind, cls)
                if sub:
                    raise Refused(
                        f"canary: {cls} on {kind} would be substituted; CARD 10 needs every class once"
                    )
                b.add("box", lang, lang, kind, eff, ())
        for j in range(K.CANARY_TB_PER_LANG):
            b.add("T-B", lang, lang, K.KINDS[j % len(K.KINDS)], "T-B3", ())
        j = 0
        for drill, n in K.CANARY_TE_PER_LANG:
            for _ in range(n):
                b.add("T-E", lang, lang, K.KINDS[j % len(K.KINDS)], "T-E", (f"drill={drill}",))
                j += 1
    return b.slots


def expected_total(genuine_n: int, look_n: int) -> int:
    """CARD 4's formula: 8 boxes x (g + l) + ceil(10 %) + census 120 + T-B 24 + T-E 30."""
    boxes = len(K.WAVE1_LANGS) * len(K.KINDS) * (genuine_n + look_n)
    census = len(K.CENSUS_PAIRS) * len(K.KINDS) * K.CENSUS_PER_KEY
    return boxes + math.ceil(boxes * K.RESERVE_SHARE - 1e-9) + census + K.TB_CASES + K.TE_CASES


def check(
    slots: Sequence[Slot], *, genuine_n: int | None = None, look_n: int | None = None
) -> list[str]:
    """Z2's manifest check: ids unique, orders unique, the counts CARD 4 / 10 owe. Empty = sound."""
    p: list[str] = []
    ids = Counter(s.slot for s in slots)
    if dup := [k for k, v in ids.items() if v > 1]:
        p.append(f"{len(dup)} opaque id(s) repeated")
    orders = Counter((s.box, s.order) for s in slots)
    if [k for k, v in orders.items() if v > 1]:
        p.append("an order hash repeats inside a box")
    waves = {s.wave for s in slots}
    if waves == {"canary"}:
        by = Counter((s.lang_a, s.part) for s in slots)
        for lang in K.WAVE1_LANGS:
            if by[(lang, "box")] != 16 or by[(lang, "T-B")] != 2 or by[(lang, "T-E")] != 2:
                p.append(
                    f"canary {lang}: {by[(lang, 'box')]} box / {by[(lang, 'T-B')]} T-B / {by[(lang, 'T-E')]} T-E"
                )
            seen = Counter(
                s.cls for s in slots if s.lang_a == lang and s.part == "box" and s.family == "L"
            )
            if sorted(seen) != sorted(K.LOOK) or set(seen.values()) != {1}:
                p.append(f"canary {lang}: the eight look-alike classes are not each once")
        if len(slots) != 40:
            p.append(f"canary: {len(slots)} slots, not 40")
    elif waves == {"wave1"}:
        if genuine_n is None or look_n is None:
            raise Refused("check of wave 1 needs its size row (genuine_n, look_n)")
        want = expected_total(genuine_n, look_n)
        if len(slots) != want:
            p.append(f"wave 1: {len(slots)} slots, CARD 4 owes {want}")
        per = Counter((s.box, s.family) for s in slots if s.part == "box")
        for box in {s.box for s in slots if s.part == "box"}:
            if per[(box, "G")] != genuine_n or per[(box, "L")] != look_n:
                p.append(f"box {box}: {per[(box, 'G')]} genuine / {per[(box, 'L')]} look-alikes")
        for kind, cls in K.SUBSTITUTE:
            if any(s.kind == kind and s.cls == cls for s in slots):
                p.append(f"{cls} written for {kind}: the substitute was not applied")
    else:
        p.append(f"one wave a manifest, got {sorted(waves)}")
    return p


def write(
    path: Path, slots: Sequence[Slot], *, salt: str, sizes: dict[str, int] | None = None
) -> str:
    """Write the frozen manifest (write-once) and return its sha256."""
    if path.exists():
        raise Refused(f"{path}: the manifest is frozen (write-once); a new manifest is a new file")
    body = {
        "kit": K.KIT_REV,
        "wave": sorted({s.wave for s in slots}),
        "sizes": sizes or {},
        "salt_sha256": hashlib.sha256(salt.encode()).hexdigest(),
        "counts": dict(sorted(Counter(f"{s.part}|{s.box}|{s.cls}" for s in slots).items())),
        "slots": [s.row() for s in slots],
    }
    data = (json.dumps(body, ensure_ascii=False, sort_keys=True, indent=0) + "\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def read(path: Path) -> list[Slot]:
    body = json.loads(path.read_text(encoding="utf-8"))
    out = []
    for r in body["slots"]:
        r = {k: v for k, v in r.items() if k != "box"}
        r["flags"] = tuple(r["flags"])
        out.append(Slot(**r))
    return out


def by_id(slots: Iterable[Slot]) -> dict[str, Slot]:
    return {s.slot: s for s in slots}
