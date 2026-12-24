"""The SENSPROOF proof line: one format, one parser, one re-check (SENS.01-SENS.07; FIX-PROPOSAL-r1.1 C.3).

STDLIB ONLY: the tool (``sensproof.engine``, ``sensproof verify``) and the test-card lint (``scripts/w9/test_card_lint.py``,
which loads this file by path) share it, so the line the tool prints and the line the lint reads cannot drift apart.

THE LINE (one line of text; ``key=value`` tokens separated by single spaces; a value is either one run of non-space
characters or a bracketed list; the ``worlds`` list separates its tokens by spaces, every other list by commas)::

    SENSPROOF case=<id> form=<COMPARISON|ONE-DIRECTION-GAIN|ONE-DIRECTION-LOSS|RATE> stage=<sizing|proof>
      method=<simulated> n_basis=<planned=n|realised=n> n_units=<n> rule=<16 hex> exemplars=<16 hex> spec=<16 hex>
      adapter=<16 hex|builtin:name> tool=<16 hex> shape=<text> floor_runs=<ids|n/a(rate)> null_run=<id|n/a(rate)>
      null_source=<independent-run|in-sample|constructed|assumed|n/a(rate)> role_release=<none|text>
      seed=<int> seed_scheme=<derived|explicit|adapter> n_outer=<min draws over every world and variant>
      worlds=[<world>:<word>:<P>/<P_lo>[@<realised>][~<variant>][(info)] ...]
      <mem_gain=<g> mem_loss=<l> | good=<p> bad=<q>> bar=<number|n/a(...)> setby=<R-id|D-id|OPEN(...)>
      scorer=<deterministic|model|reader|owner> scorer_canary=<yes|no|n/a>
      params_measured=[...] params_assumed=[...] params_fixed=[...] n_floor=<n|n/a(...)> retrospective=<yes|no>
      [<case fields>] verdict=<PROVEN|NOT-PROVEN|SIZING-ONLY> [why=<reason,reason,...>]

A WORLD's name starts with its KIND (``gain``, ``loss``, ``null``, ``good``, ``bad``) followed by the end of the name,
``@<nominal size>``, ``-`` or ``_`` (``good@0.05``, ``bad-omission``, ``null``). P is rounded to 4 decimals; P_lo is
FLOORED to 4 decimals, so a printed P_lo >= 0.95 holds only when the unrounded bound does (a lint reading the line never
passes a world the tool failed). ``~<variant>`` names the variant (plant shape, twin model) that governs the world: the
WORST of the world's variants. ``(info)`` marks a world printed for information that the form does not owe.

THE PROVEN RULE (``recheck``; the engine's ``core.decide`` applies the same rule to its in-memory figures):
  stage=proof; method simulated with an integer seed and n_outer >= 1000; rule= and exemplars= 16 hex characters; every
  KIND the form owes present among the owed worlds (COMPARISON gain + loss + null; ONE-DIRECTION-GAIN gain + null;
  ONE-DIRECTION-LOSS loss + null; RATE good + bad); no world declares NO READING; one word per kind, and kinds whose
  actions differ carry different words (SENS.04); every owed world P_lo >= 0.95 and its realised size >= 0.98 of its
  nominal (SENS.05); a form that owes a null: null_source=independent-run and a null_run that is named and is not one of
  the floor_runs (SENS.07); scorer model or reader: scorer_canary=yes; scorer owner: never (SENS.11); no assumed
  parameter (SENS.03: assumed inputs are sizing); a numeric bar strictly between good and bad (RATE) or strictly below
  the smallest effect (COMPARISON, ONE-DIRECTION; SENS.05); every owed plant AT the smallest effect, named
  ``kind@size``, with its realised size printed and within [0.98, 1.05] x nominal (SENS.05; the cap is controller
  D-1823; a RATE stated as a right share, good > bad, is banded on 1 - realised against 1 - nominal, D-1829); not a
  sizing-only adapter (builtin:rate_binomial); a key stated once.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

P_MIN = 0.95
REALISED_MIN = 0.98
#: Controller D-1823 (REVIEW-SENS-code MAJOR-2 (b)): a plant may not realise above 1.05 x its nominal size (a test that
#: only sees an effect larger than the smallest one is not proven at the smallest one; W1-7's good plant realises 1.0198).
REALISED_MAX = 1.05
#: Adapters whose line is SIZING ONLY whatever the spec says (REVIEW-SENS-code MAJOR-1): a binomial model assumes
#: independent units and resamples none of the reading's own exemplars (SENS.01, SENS.03).
SIZING_ONLY_ADAPTERS = ("builtin:rate_binomial",)
PLANTED_KINDS = ("gain", "loss", "good", "bad")
N_OUTER_MIN = 1000
FORMS = ("COMPARISON", "ONE-DIRECTION-GAIN", "ONE-DIRECTION-LOSS", "RATE")
#: The worlds each form OWES (SENS.02).
OWED_KINDS: dict[str, tuple[str, ...]] = {
    "COMPARISON": ("gain", "loss", "null"),
    "ONE-DIRECTION-GAIN": ("gain", "null"),
    "ONE-DIRECTION-LOSS": ("loss", "null"),
    "RATE": ("good", "bad"),
}
KINDS = ("gain", "loss", "null", "good", "bad")
NULL_FORMS = ("COMPARISON", "ONE-DIRECTION-GAIN", "ONE-DIRECTION-LOSS")
SCORERS = ("deterministic", "model", "reader", "owner")
NULL_SOURCES = ("independent-run", "in-sample", "constructed", "assumed", "n/a(rate)")
#: The keys every proof line carries (in print order; ``why`` and case fields are optional).
REQUIRED_KEYS: tuple[str, ...] = (
    "case",
    "form",
    "stage",
    "method",
    "n_basis",
    "n_units",
    "rule",
    "exemplars",
    "spec",
    "adapter",
    "tool",
    "shape",
    "floor_runs",
    "null_run",
    "null_source",
    "role_release",
    "seed",
    "seed_scheme",
    "n_outer",
    "worlds",
    "bar",
    "setby",
    "scorer",
    "scorer_canary",
    "params_measured",
    "params_assumed",
    "params_fixed",
    "n_floor",
    "retrospective",
    "verdict",
)
#: The smallest-effect keys by form (FIX-PROPOSAL-r1.1 B.2 T6).
EFFECT_KEYS: dict[str, tuple[str, ...]] = {
    "COMPARISON": ("mem_gain", "mem_loss"),
    "ONE-DIRECTION-GAIN": ("mem_gain",),
    "ONE-DIRECTION-LOSS": ("mem_loss",),
    "RATE": ("good", "bad"),
}
PREFIX = "SENSPROOF"
_TOKEN = re.compile(r"(?P<key>[A-Za-z_][A-Za-z0-9_]*)=(?P<val>\[[^\]]*\]|\S+)")
_WORLD = re.compile(
    r"^(?P<name>[^:\s]+):(?P<word>[^:\s]+):(?P<p>[0-9]*\.?[0-9]+)/(?P<plo>[0-9]*\.?[0-9]+)"
    r"(?:@(?P<real>-?[0-9]*\.?[0-9]+(?:e-?[0-9]+)?))?(?:~(?P<variant>[^\s(]+))?(?P<info>\(info\))?$"
)
_KIND_NAME = re.compile(r"^(?P<kind>gain|loss|null|good|bad)(?:$|(?P<sep>[@_-])(?P<rest>.*)$)")
_NOMINAL = re.compile(r"^(?P<num>-?[0-9]*\.?[0-9]+)")
_HEX16 = re.compile(r"^[0-9a-f]{16}$")
_NUM = re.compile(r"^-?[0-9]*\.?[0-9]+(?:e-?[0-9]+)?$")


class LineError(ValueError):
    """The text is not one well-formed SENSPROOF line."""


@dataclass(frozen=True)
class WorldToken:
    name: str
    word: str
    p: float
    p_lo: float
    realised: float | None
    variant: str | None
    info: bool

    @property
    def kind(self) -> str | None:
        return kind_of(self.name)

    @property
    def nominal(self) -> float | None:
        return nominal_of(self.name)


@dataclass
class ProofLine:
    fields: dict[str, str]
    worlds: list[WorldToken] = field(default_factory=list)
    order: list[str] = field(default_factory=list)

    def get(self, key: str, default: str | None = None) -> str | None:
        return self.fields.get(key, default)

    def list_of(self, key: str) -> list[str]:
        return parse_list(self.fields.get(key, "[]"))


def kind_of(name: str) -> str | None:
    """The KIND a world name starts with (``good@0.05`` -> good), or None."""
    m = _KIND_NAME.match(name)
    return m.group("kind") if m else None


def nominal_of(name: str) -> float | None:
    """The nominal planted size a world name carries after ``@`` (``gain@0.05-spread`` -> 0.05), or None."""
    m = _KIND_NAME.match(name)
    if not m or m.group("sep") != "@":
        return None
    n = _NOMINAL.match(m.group("rest") or "")
    return float(n.group("num")) if n else None


def floor4(x: float) -> float:
    """``x`` floored to 4 decimals (a printed lower bound never exceeds the true one)."""
    return math.floor(x * 10000.0 + 1e-9) / 10000.0


def fmt_list(items: Sequence[str], sep: str = ",") -> str:
    for it in items:
        if not it or any(c.isspace() for c in it) or any(c in it for c in "[]"):
            raise LineError(f"a list item must be non-empty with no space or bracket: {it!r}")
        if sep == "," and "," in it:
            raise LineError(f"a comma-list item may not contain a comma: {it!r}")
    return "[" + sep.join(items) + "]"


def parse_list(val: str) -> list[str]:
    if not (val.startswith("[") and val.endswith("]")):
        raise LineError(f"not a bracketed list: {val!r}")
    body = val[1:-1].strip()
    if not body:
        return []
    return [x for x in re.split(r"[,\s]+", body) if x]


def fmt_world(w: WorldToken) -> str:
    if kind_of(w.name) is None:
        raise LineError(f"world name {w.name!r} does not start with a kind ({', '.join(KINDS)})")
    if ":" in w.name or ":" in w.word or any(c.isspace() for c in w.name + w.word):
        raise LineError(f"world name / word may not hold ':' or a space: {w.name!r} {w.word!r}")
    s = f"{w.name}:{w.word}:{w.p:.4f}/{floor4(w.p_lo):.4f}"
    if w.realised is not None:
        s += f"@{w.realised:.4g}"
    if w.variant:
        s += f"~{w.variant}"
    if w.info:
        s += "(info)"
    return s


def format_line(
    fields: Mapping[str, str], worlds: Sequence[WorldToken], extra: Mapping[str, str] | None = None
) -> str:
    """The proof line from its fields (every REQUIRED_KEYS key except ``worlds``; the effect keys of the form; case
    fields in ``extra``). Values must hold no whitespace; ``why`` goes last."""
    missing = [k for k in REQUIRED_KEYS if k != "worlds" and k not in fields]
    if missing:
        raise LineError(f"missing fields: {','.join(missing)}")
    form = fields["form"]
    vals: dict[str, str] = {}
    for k, v in fields.items():
        if k == "worlds":
            raise LineError("worlds go in the worlds argument")
        vals[k] = str(v)
    for k, v in (extra or {}).items():
        if k in vals or k in ("worlds", "why"):
            raise LineError(f"case field {k!r} collides with a line key")
        vals[k] = str(v)
    for k, v in vals.items():
        if not v or any(c.isspace() for c in v):
            raise LineError(f"field {k}={v!r}: empty or holds whitespace")
    head_keys = [k for k in REQUIRED_KEYS if k not in ("worlds", "verdict")]
    eff = list(EFFECT_KEYS.get(form, ()))
    out = [PREFIX]
    for k in head_keys:
        if k == "bar":
            for e in eff:
                if e not in vals:
                    raise LineError(f"form {form} needs {e}=")
                out.append(f"{e}={vals[e]}")
        out.append(f"{k}={vals[k]}")
        if k == "n_outer":
            out.append("worlds=[" + " ".join(fmt_world(w) for w in worlds) + "]")
    known = set(head_keys) | set(eff) | {"verdict", "why"}
    for k, v in vals.items():
        if k not in known:
            out.append(f"{k}={v}")
    out.append(f"verdict={vals['verdict']}")
    if "why" in vals:
        out.append(f"why={vals['why']}")
    return " ".join(out)


def parse_line(text: str) -> ProofLine:
    """Parse one proof line (the text may carry a prefix before ``SENSPROOF ``, e.g. a keyed file's line). Raises
    LineError on a missing prefix, a duplicated key, a malformed worlds list or stray text between tokens."""
    i = text.find(PREFIX + " ")
    if i < 0:
        raise LineError("no 'SENSPROOF ' prefix on the line")
    body = text[i + len(PREFIX) + 1 :].rstrip("\n")
    fields: dict[str, str] = {}
    order: list[str] = []
    pos = 0
    for m in _TOKEN.finditer(body):
        gap = body[pos : m.start()]
        if gap.strip():
            raise LineError(f"stray text on the line: {gap.strip()[:40]!r}")
        k = m.group("key")
        if k in fields:
            raise LineError(f"key {k!r} stated twice")
        fields[k] = m.group("val")
        order.append(k)
        pos = m.end()
    if body[pos:].strip():
        raise LineError(f"stray text at the end of the line: {body[pos:].strip()[:40]!r}")
    worlds: list[WorldToken] = []
    if "worlds" in fields:
        for tok in parse_list(fields["worlds"]):
            wm = _WORLD.match(tok)
            if not wm:
                raise LineError(f"malformed world token {tok!r}")
            worlds.append(
                WorldToken(
                    name=wm.group("name"),
                    word=wm.group("word"),
                    p=float(wm.group("p")),
                    p_lo=float(wm.group("plo")),
                    realised=float(wm.group("real")) if wm.group("real") is not None else None,
                    variant=wm.group("variant"),
                    info=bool(wm.group("info")),
                )
            )
    return ProofLine(fields=fields, worlds=worlds, order=order)


def is_no_reading(word: str) -> bool:
    return re.sub(r"[\s_-]+", " ", word.strip().upper()) == "NO READING"


def _num(v: str | None) -> float | None:
    if v is None or not _NUM.match(v):
        return None
    return float(v)


def word_problems(form: str, kinds_words: Sequence[tuple[str, str]]) -> list[str]:
    """SENS.04 on (kind, word) pairs of the OWED worlds: owed kinds present, no NO READING, one word per kind, and kinds
    whose actions differ carry different words. Shared by ``recheck``, the engine and the spec loader."""
    out: list[str] = []
    owed = OWED_KINDS.get(form)
    if owed is None:
        return [f"form {form!r} is not one of {', '.join(FORMS)}"]
    by_kind: dict[str, set[str]] = {}
    for kind, word in kinds_words:
        if kind not in KINDS:
            out.append(f"world kind {kind!r} is not one of {', '.join(KINDS)}")
            continue
        if kind not in owed:
            out.append(f"form {form} owes no {kind} world (mark it (info))")
            continue
        if is_no_reading(word):
            out.append(f"a {kind} world declares NO READING (never a correct verdict, SENS.04)")
        by_kind.setdefault(kind, set()).add(word)
    for kind in owed:
        if kind not in by_kind:
            out.append(f"missing-world:{kind} (form {form} owes {'+'.join(owed)})")
    for kind, words in sorted(by_kind.items()):
        if len(words) > 1:
            out.append(f"the {kind} worlds declare different words ({'/'.join(sorted(words))})")
    present = [k for k in owed if k in by_kind and len(by_kind[k]) == 1]
    for i, a in enumerate(present):
        for b in present[i + 1 :]:
            if by_kind[a] == by_kind[b]:
                out.append(
                    f"the {a} and {b} worlds declare the same word {next(iter(by_kind[a]))} (their actions differ: "
                    "the rule cannot tell them apart, SENS.04)"
                )
    return out


def bar_problem(form: str, bar: float | None, sizes: Mapping[str, float | None]) -> str | None:
    """SENS.05 / SENS.02: a RATE bar strictly between good and bad; a comparison's bar strictly below each owed
    smallest effect (in magnitude). None when the bar is fine or not numeric (the reviewer judges a non-numeric bar)."""
    if bar is None:
        return None
    if form == "RATE":
        g, b = sizes.get("good"), sizes.get("bad")
        if g is None or b is None:
            return "bar given but good / bad not numeric"
        if not (min(g, b) < bar < max(g, b)):
            return (
                f"bar {bar:g} is not strictly between good {g:g} and bad {b:g} (SENS.02, SENS.05)"
            )
        return None
    for key in EFFECT_KEYS.get(form, ()):
        s = sizes.get(key)
        if s is None:
            return f"bar given but {key} not numeric"
        if not abs(bar) < abs(s):
            return f"bar {bar:g} is not strictly below the smallest effect {key}={s:g} (SENS.05: a plant on the bar never proves)"
    return None


def size_problem(
    name: str, kind: str | None, nominal: float | None, sizes: Mapping[str, float | None]
) -> str | None:
    """SENS.05 / SENS.02: an owed planted world sits AT the smallest effect (a gain of C0's smallest gain, a bad rate of
    the card's bad rate); a larger plant proves nothing about the size the decision turns on."""
    if kind in (None, "null") or nominal is None:
        return None
    key = {"gain": "mem_gain", "loss": "mem_loss", "good": "good", "bad": "bad"}[kind]
    s = sizes.get(key)
    if s is None:
        return None
    if abs(abs(nominal) - abs(s)) > 1e-9 * max(1.0, abs(s)):
        return f"world {name}: planted at {nominal:g}, not at the smallest effect {key}={s:g} (SENS.05)"
    return None


def right_share(form: str, sizes: Mapping[str, float | None]) -> bool:
    """A RATE stated as a RIGHT share (a precision): good > bad. Its plants are banded on the share that counts AGAINST
    the rule, 1 - realised against 1 - nominal (controller D-1829, route (i))."""
    g, b = sizes.get("good"), sizes.get("bad")
    return form == "RATE" and g is not None and b is not None and g > b


def plant_problem(
    name: str,
    kind: str | None,
    nominal: float | None,
    realised: float | None,
    right: bool = False,
) -> tuple[str, str] | None:
    """SENS.05 on one owed planted world (gain / loss / good / bad): it names its size (``kind@size``), prints its
    realised size, and realises within [0.98, 1.05] x nominal (REALISED_MIN; REALISED_MAX, D-1823). For a RATE stated
    as a right share (``right``, see ``right_share``) the good / bad band is measured on the share that counts AGAINST
    the rule: (1 - realised) within [0.98, 1.05] x (1 - nominal), both stated as shares in [0, 1] (D-1829). Returns (code, text) or None. Shared by
    ``core.decide`` (every variant) and ``recheck`` (the printed, governing variant)."""
    if kind not in PLANTED_KINDS:
        return None
    if nominal is None:
        return (
            "no-nominal-size",
            f"world {name}: an owed plant names no size (write it as {kind}@<size>, SENS.05)",
        )
    if realised is None:
        return (
            "no-realised-size",
            f"world {name}: nominal {nominal:g} but no realised size printed (SENS.05)",
        )
    if right and kind in ("good", "bad"):
        if not (0.0 <= nominal <= 1.0 and 0.0 <= realised <= 1.0):
            return (
                "not-a-share",
                f"world {name}: a right-share RATE states its plant as shares in [0, 1] (nominal {nominal:g}, "
                f"realised {realised:g}; 1 - share is the share against the rule only then, D-1829)",
            )
        r, n, what = 1.0 - realised, 1.0 - nominal, "the share against the rule (1 - realised) "
    else:
        r, n, what = realised, nominal, ""
    if abs(r) < REALISED_MIN * abs(n) - 1e-12:
        return (
            "short",
            f"world {name}: {what}realised {r:g} short of {REALISED_MIN} x {n:g} (SENS.05)",
        )
    if abs(r) > REALISED_MAX * abs(n) + 1e-12:
        return (
            f"over-{REALISED_MAX:g}",
            f"world {name}: {what}realised {r:g} above {REALISED_MAX} x {n:g} (SENS.05, D-1823)",
        )
    return None


def recheck(pl: ProofLine) -> list[str]:
    """Every reason the line does not stand as a PROVEN proof line, re-derived from its printed fields (the lint and
    ``sensproof verify`` use this; an empty list = PROVEN stands)."""
    out: list[str] = []
    f = pl.fields
    missing = [k for k in REQUIRED_KEYS if k not in f]
    if missing:
        out.append(f"missing keys: {','.join(missing)}")
    form = f.get("form", "")
    if form not in FORMS:
        out.append(f"form={form or '-'} is not one of {', '.join(FORMS)}")
        return out
    if f.get("stage") != "proof":
        out.append(f"stage={f.get('stage')} (a sizing line never proves, SENS.03)")
    if f.get("verdict") != "PROVEN":
        out.append(f"verdict={f.get('verdict')}")
    if f.get("adapter") in SIZING_ONLY_ADAPTERS:
        out.append(
            f"adapter={f.get('adapter')} is a sizing model: its line never proves (SENS.01, SENS.03)"
        )
    if f.get("method") != "simulated":
        out.append(
            f"method={f.get('method')} (a proof line is simulated on the reading's exemplars)"
        )
    try:
        n_outer = int(f.get("n_outer", ""))
        if n_outer < N_OUTER_MIN:
            out.append(f"n_outer={n_outer} < {N_OUTER_MIN}")
    except ValueError:
        out.append(f"n_outer={f.get('n_outer')} is not an integer")
    try:
        int(f.get("seed", ""))
    except ValueError:
        out.append(f"seed={f.get('seed')} is not an integer")
    for key in ("rule", "exemplars"):
        if not _HEX16.match(f.get(key, "")):
            out.append(f"{key}= is not 16 hex characters")
    owed = [w for w in pl.worlds if not w.info]
    for w in owed:
        if w.kind is None:
            out.append(f"world {w.name}: the name does not start with a kind")
    out.extend(word_problems(form, [(w.kind, w.word) for w in owed if w.kind is not None]))
    for w in owed:
        if w.p_lo < P_MIN:
            out.append(f"world {w.name}: P_lo {w.p_lo:.4f} < {P_MIN}")
        if w.p_lo > w.p + 1e-9 or w.p > 1.0:
            out.append(f"world {w.name}: P {w.p} / P_lo {w.p_lo} inconsistent")
        pp = plant_problem(
            w.name,
            w.kind,
            w.nominal,
            w.realised,
            right_share(form, {k: _num(f.get(k)) for k in EFFECT_KEYS[form]}),
        )
        if pp:
            out.append(pp[1])
    if form in NULL_FORMS:
        if f.get("null_source") != "independent-run":
            out.append(
                f"null_source={f.get('null_source')} (SENS.07: the null is a run that set nothing in the rule)"
            )
        nr = f.get("null_run", "")
        floors = [x for x in re.split(r"[+,]", f.get("floor_runs", "")) if x]
        if not nr or nr.lower() in ("none", "n/a", "-") or nr.startswith("n/a") or nr in floors:
            out.append(f"null_run={nr or '-'} missing or among floor_runs={f.get('floor_runs')}")
    sc = f.get("scorer")
    if sc not in SCORERS:
        out.append(f"scorer={sc} is not one of {', '.join(SCORERS)}")
    elif sc in ("model", "reader") and f.get("scorer_canary") != "yes":
        out.append(
            f"scorer={sc} owes scorer_canary=yes (a canary of planted outputs through the real scorer)"
        )
    elif sc == "owner":
        out.append("scorer=owner: an owner sitting is not an evaluation (SENS.11)")
    try:
        assumed = pl.list_of("params_assumed")
        if assumed:
            out.append(
                f"assumed parameters on a proof line: {','.join(assumed)} (SENS.03: assumed inputs are sizing)"
            )
        pl.list_of("params_measured")
        pl.list_of("params_fixed")
    except LineError as e:
        out.append(f"parameter split: {e}")
    sizes = {k: _num(f.get(k)) for k in EFFECT_KEYS[form]}
    for k, v in sizes.items():
        if v is None:
            out.append(f"{k}={f.get(k)} is not a number")
    bp = bar_problem(form, _num(f.get("bar")), sizes)
    if bp:
        out.append(bp)
    for w in owed:
        sp = size_problem(w.name, w.kind, w.nominal, sizes)
        if sp:
            out.append(sp)
    return out
