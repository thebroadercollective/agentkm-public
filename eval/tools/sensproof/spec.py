"""PROOF spec (TOML): what one proof runs (FIX-PROPOSAL-r1.1 C.2). Loaded and validated here; run by ``sensproof.engine``.

A spec names the reading's FORM and STAGE, the VERDICT RULE file, the EXEMPLARS, the ADAPTER (the kit's own code that
draws one world with the kit's real verdict function, SENS.12; or a built-in), the WORLDS with the word the card
declares for each (SENS.04), the smallest effect and the bar (SENS.05, SENS.09), the null's provenance (SENS.07), the
scorer and its canary, the PARAMETERS each marked measured / assumed / fixed, the seed and the draws.

    case = "W17-S0"                      # no whitespace
    form = "RATE"                        # COMPARISON | ONE-DIRECTION-GAIN | ONE-DIRECTION-LOSS | RATE
                                         # (DETERMINISTIC owes no proof line: refused, SENS.02)
    stage = "sizing"                     # sizing | proof
    retrospective = false
    rule = "kit/rule_w17.py"             # the verdict rule file; built-in adapters: "path.py:function" (imported)
    shape = "pool-exact-K;worse-of(spread,chunk)"
    scorer = "reader"                    # deterministic | model | reader | owner
    scorer_canary = "no"                 # yes | no | n/a
    seed = 20261210
    n_outer = 10000                      # draws per world and variant (>= 1000 for a proof)
    chunk = 0                            # draws per seeded chunk; 0 = one chunk per world and variant
    n_basis = "planned"                  # planned | realised
    n_units = 150                        # optional when the adapter reports it
    n_grid = [60, 96, 150]               # optional: the n floor sweep (adapters with ACCEPTS_N_UNITS only)
    code = ["kit/sens_w17.py"]           # optional: code the adapter imports beyond the rule file; hashed into the
                                         # line's code= field (REVIEW-SENS-code m5)
    [adapter]  path = "w17_adapter.py"  sha256 = "<64 hex>"        (or: builtin = "rate_binomial")
    [exemplars] primary = "local-only/sample.jsonl"   [exemplars.inputs] frame = "local-only/frame.jsonl"
    [null] source = "independent-run"  run = "AA_BLD"  floor_runs = "AA+AA_CAP"  role_release = "none"
    [effect] good = 0.05  bad = 0.20  bar = 0.13  setby = "D-1754"   (COMPARISON: gain / loss; ONE-DIRECTION: one)
    [[worlds]] name = "good@0.05"  kind = "good"  expected = "PASS"  variants = ["spread", "chunk"]
               key = "good"  owed = true  [worlds.params] w = 0.05  [worlds.seeds] spread = 20261211
    [n_outer_by_variant] shared = 16000
    [params.c_real] value = 0.85  source = "assumed"  note = "card bracket centre"
    [stop] key = "stop"  n_outer = 10000  [stop.params] ...     (n8: the chance a blinded re-run stops)

Relative paths resolve against the spec file's directory. ``[worlds.params]`` define the PLANT only (its rate, its
shape's knobs); every other input to a draw (reader figures, floors, sigmas) goes in ``[params]`` with its source, so
the measured / assumed / fixed split covers it.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sensproof.line import (
    EFFECT_KEYS,
    FORMS,
    KINDS,
    NULL_FORMS,
    NULL_SOURCES,
    SCORERS,
    kind_of,
    nominal_of,
)

BUILTINS = ("rate_binomial", "paired_bootstrap")
STAGES = ("sizing", "proof")
SOURCES = ("measured", "assumed", "fixed")
MAX_WORKERS = 8
_ID = re.compile(r"^[A-Za-z0-9_.+:@()/-]+$")
_PNAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class SpecError(ValueError):
    """The spec is malformed: the tool refuses to run it."""


@dataclass(frozen=True)
class WorldSpec:
    name: str
    kind: str
    expected: str
    nominal: float | None
    key: str
    owed: bool
    variants: tuple[str, ...]
    params: dict[str, Any]
    seeds: dict[str, int]


@dataclass(frozen=True)
class Param:
    name: str
    value: Any
    source: str
    note: str


@dataclass
class Spec:
    path: Path
    sha256: str
    case: str
    form: str
    stage: str
    retrospective: bool
    rule: Path
    rule_function: str | None
    shape: str
    scorer: str
    scorer_canary: str
    seed: int
    n_outer: int
    chunk: int
    n_basis: str
    n_units: int | None
    n_grid: list[int]
    workers: int
    adapter_path: Path | None
    adapter_sha256: str | None
    builtin: str | None
    exemplars: dict[str, Path]
    null_source: str
    null_run: str
    floor_runs: str
    role_release: str
    effect: dict[str, Any]
    setby: str
    worlds: list[WorldSpec]
    n_outer_by_variant: dict[str, int]
    params: dict[str, Param]
    stop: dict[str, Any] | None = None
    extra: dict[str, str] = field(default_factory=dict)
    code: list[Path] = field(default_factory=list)

    def n_outer_for(self, variant: str) -> int:
        return int(self.n_outer_by_variant.get(variant, self.n_outer))

    def param_values(self) -> dict[str, Any]:
        return {k: p.value for k, p in self.params.items()}

    def split(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {s: [] for s in SOURCES}
        for k, p in sorted(self.params.items()):
            out[p.source].append(k)
        return out

    def sizes(self) -> dict[str, float | None]:
        """The smallest-effect sizes by line key (mem_gain / mem_loss / good / bad)."""
        src = {"mem_gain": "gain", "mem_loss": "loss", "good": "good", "bad": "bad"}
        out: dict[str, float | None] = {}
        for k in EFFECT_KEYS[self.form]:
            v = self.effect.get(src[k])
            out[k] = float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None
        return out

    def bar(self) -> float | None:
        v = self.effect.get("bar")
        return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None

    def bar_text(self) -> str:
        v = self.effect.get("bar")
        if v is None:
            return "n/a(no-bar-declared)"
        if isinstance(v, int | float) and not isinstance(v, bool):
            return f"{float(v):g}"
        return _token(str(v))


def _token(s: str) -> str:
    """A free-text spec value as one line token (whitespace -> '_')."""
    t = re.sub(r"\s+", "_", s.strip())
    return t or "-"


def _req(d: dict[str, Any], key: str, typ: type | tuple[type, ...], where: str) -> Any:
    if key not in d:
        raise SpecError(f"{where}: missing '{key}'")
    v = d[key]
    if isinstance(v, bool) and typ in (int, float, (int, float)):
        raise SpecError(f"{where}: '{key}' must be a number")
    if not isinstance(v, typ):
        raise SpecError(f"{where}: '{key}' has the wrong type ({type(v).__name__})")
    return v


def _path(base: Path, s: str) -> Path:
    p = Path(s).expanduser()
    return p if p.is_absolute() else (base / p)


def load(path: Path | str) -> Spec:
    """Load and validate a PROOF spec; raises SpecError on anything the tool must refuse."""
    path = Path(path).resolve()
    raw = path.read_bytes()
    try:
        d = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise SpecError(f"{path}: not TOML: {e}") from e
    base = path.parent
    case = _req(d, "case", str, "spec")
    if not _ID.match(case):
        raise SpecError(f"case {case!r}: letters, digits and _ . + : @ ( ) / - only")
    form = _req(d, "form", str, "spec")
    if form == "DETERMINISTIC":
        raise SpecError(
            "form DETERMINISTIC owes no proof line (SENS.02): C3 both ways (a planted case fires, a clean case does "
            "not) and byte-identical scoring discharge it"
        )
    if form not in FORMS:
        raise SpecError(f"form {form!r} is not one of {', '.join(FORMS)} (or DETERMINISTIC)")
    stage = _req(d, "stage", str, "spec")
    if stage not in STAGES:
        raise SpecError(f"stage {stage!r} is not one of {', '.join(STAGES)}")
    retrospective = bool(d.get("retrospective", False))
    rule_s = _req(d, "rule", str, "spec")
    rule_function = None
    adapter = d.get("adapter") or {}
    if not isinstance(adapter, dict):
        raise SpecError("[adapter] must be a table")
    builtin = adapter.get("builtin")
    if builtin is not None:
        if builtin not in BUILTINS:
            raise SpecError(f"adapter.builtin {builtin!r} is not one of {', '.join(BUILTINS)}")
        if ":" not in rule_s:
            raise SpecError(
                "a built-in adapter imports the kit's verdict function: rule = 'path.py:function'"
            )
        rule_s, rule_function = rule_s.rsplit(":", 1)
        if not _PNAME.match(rule_function):
            raise SpecError(f"rule function {rule_function!r} is not an identifier")
        adapter_path, adapter_sha = None, None
    else:
        adapter_path = _path(base, _req(adapter, "path", str, "[adapter]"))
        adapter_sha = _req(adapter, "sha256", str, "[adapter]").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", adapter_sha):
            raise SpecError("[adapter] sha256 must be 64 hex characters (the adapter is pinned)")
    rule = _path(base, rule_s)
    if not rule.is_file():
        raise SpecError(f"rule file {rule} does not exist")
    shape = _token(str(d.get("shape", "unspecified")))
    scorer = _req(d, "scorer", str, "spec")
    if scorer not in SCORERS:
        raise SpecError(f"scorer {scorer!r} is not one of {', '.join(SCORERS)}")
    canary = str(d.get("scorer_canary", "n/a"))
    if canary not in ("yes", "no", "n/a"):
        raise SpecError("scorer_canary must be yes, no or n/a")
    seed = _req(d, "seed", int, "spec")
    n_outer = _req(d, "n_outer", int, "spec")
    if n_outer < 1:
        raise SpecError("n_outer must be >= 1")
    chunk = int(d.get("chunk", 0))
    if chunk < 0:
        raise SpecError("chunk must be >= 0 (0 = one chunk per world and variant)")
    n_basis = str(d.get("n_basis", "planned"))
    if n_basis not in ("planned", "realised"):
        raise SpecError("n_basis must be planned or realised")
    n_units = d.get("n_units")
    if n_units is not None and (
        not isinstance(n_units, int) or isinstance(n_units, bool) or n_units < 1
    ):
        raise SpecError("n_units must be a positive integer")
    n_grid = d.get("n_grid", [])
    if not isinstance(n_grid, list) or any(
        not isinstance(x, int) or isinstance(x, bool) or x < 1 for x in n_grid
    ):
        raise SpecError("n_grid must be a list of positive integers")
    workers = int(d.get("workers", 1))
    if not 1 <= workers <= MAX_WORKERS:
        raise SpecError(f"workers {workers}: the pool is 1..{MAX_WORKERS} (heavy-compute rule)")
    ex = d.get("exemplars") or {}
    if not isinstance(ex, dict):
        raise SpecError("[exemplars] must be a table")
    exemplars: dict[str, Path] = {}
    if "primary" in ex:
        exemplars["primary"] = _path(base, str(ex["primary"]))
    for k, v in (ex.get("inputs") or {}).items():
        if not _PNAME.match(k) or k == "primary":
            raise SpecError(f"exemplars.inputs key {k!r}")
        exemplars[k] = _path(base, str(v))
    for k, p in exemplars.items():
        if not p.exists():
            raise SpecError(f"exemplar {k} = {p} does not exist")
    nl = d.get("null") or {}
    if form in NULL_FORMS:
        null_source = str(nl.get("source", "assumed"))
        if null_source not in NULL_SOURCES or null_source == "n/a(rate)":
            raise SpecError(
                f"null.source {null_source!r} is not one of independent-run, in-sample, constructed, assumed"
            )
        null_run = _token(str(nl.get("run", "none")))
        floor_runs = _token(str(nl.get("floor_runs", "none")))
    else:
        if nl and any(k in nl for k in ("source", "run", "floor_runs")):
            raise SpecError(
                "a RATE reading owes no null world: drop [null] source / run / floor_runs"
            )
        null_source, null_run, floor_runs = "n/a(rate)", "n/a(rate)", "n/a(rate)"
    role_release = _token(str(nl.get("role_release", "none")))
    effect = d.get("effect") or {}
    if not isinstance(effect, dict):
        raise SpecError("[effect] must be a table")
    allowed = {
        "COMPARISON": {"gain", "loss"},
        "ONE-DIRECTION-GAIN": {"gain"},
        "ONE-DIRECTION-LOSS": {"loss"},
        "RATE": {"good", "bad"},
    }[form] | {"bar", "setby", "unit"}
    stray = sorted(set(effect) - allowed)
    if stray:
        raise SpecError(f"[effect] keys {stray} do not belong to form {form}")
    setby = _token(str(effect.get("setby", "OPEN(SENS.09)")))
    worlds_raw = d.get("worlds")
    if not isinstance(worlds_raw, list) or not worlds_raw:
        raise SpecError("at least one [[worlds]] table")
    worlds: list[WorldSpec] = []
    seen: set[str] = set()
    for i, w in enumerate(worlds_raw):
        where = f"worlds[{i}]"
        if not isinstance(w, dict):
            raise SpecError(f"{where} must be a table")
        name = _req(w, "name", str, where)
        if name in seen:
            raise SpecError(f"{where}: world name {name!r} stated twice")
        seen.add(name)
        if ":" in name or any(c.isspace() for c in name) or "~" in name or "(" in name:
            raise SpecError(
                f"{where}: world name {name!r} may not hold ':', '~', '(' or whitespace"
            )
        kind = _req(w, "kind", str, where)
        if kind not in KINDS:
            raise SpecError(f"{where}: kind {kind!r} is not one of {', '.join(KINDS)}")
        if kind_of(name) != kind:
            raise SpecError(
                f"{where}: the name {name!r} must start with its kind {kind!r} (then end, '@', '-' or '_')"
            )
        expected = _req(w, "expected", str, where)
        if not expected or ":" in expected or any(c.isspace() for c in expected):
            raise SpecError(
                f"{where}: expected word {expected!r} (one token; NO READING is never correct anyway)"
            )
        name_nom = nominal_of(name)
        nominal = w.get("nominal", name_nom)
        if nominal is not None:
            if isinstance(nominal, bool) or not isinstance(nominal, int | float):
                raise SpecError(f"{where}: nominal must be a number")
            nominal = float(nominal)
            if name_nom is None or abs(name_nom - nominal) > 1e-12 * max(1.0, abs(nominal)):
                raise SpecError(
                    f"{where}: nominal {nominal:g} must be written in the name as '{kind}@{nominal:g}'"
                )
        if kind == "null" and nominal is not None:
            raise SpecError(f"{where}: a null world carries no planted size")
        variants = w.get("variants", ["main"])
        if (
            not isinstance(variants, list)
            or not variants
            or any(
                not isinstance(v, str) or not _PNAME.match(v.replace("-", "_")) for v in variants
            )
        ):
            raise SpecError(f"{where}: variants must be a non-empty list of names")
        if len(set(variants)) != len(variants):
            raise SpecError(f"{where}: a variant named twice")
        seeds = w.get("seeds") or {}
        if not isinstance(seeds, dict) or any(
            k not in variants or not isinstance(v, int) or isinstance(v, bool)
            for k, v in seeds.items()
        ):
            raise SpecError(f"{where}: seeds must map this world's variants to integers")
        params = w.get("params") or {}
        if not isinstance(params, dict):
            raise SpecError(f"{where}: params must be a table")
        worlds.append(
            WorldSpec(
                name=name,
                kind=kind,
                expected=expected,
                nominal=nominal,
                key=str(w.get("key", name)),
                owed=bool(w.get("owed", True)),
                variants=tuple(variants),
                params=dict(params),
                seeds={k: int(v) for k, v in seeds.items()},
            )
        )
    explicit = [w for w in worlds if w.seeds]
    if explicit and chunk:
        raise SpecError(
            "explicit per-variant seeds run one chunk per world and variant: set chunk = 0"
        )
    if explicit and any(set(w.seeds) != set(w.variants) for w in worlds):
        raise SpecError(
            "explicit seeds are all or none: every world names a seed for every one of its variants"
        )
    nbv = d.get("n_outer_by_variant") or {}
    if not isinstance(nbv, dict) or any(
        not isinstance(v, int) or isinstance(v, bool) or v < 1 for v in nbv.values()
    ):
        raise SpecError("n_outer_by_variant must map variant names to positive integers")
    params: dict[str, Param] = {}
    for k, p in (d.get("params") or {}).items():
        if not _PNAME.match(k):
            raise SpecError(f"param name {k!r}")
        if not isinstance(p, dict) or "value" not in p:
            raise SpecError(f"params.{k}: a table with value, source and note")
        src = str(p.get("source", ""))
        if src not in SOURCES:
            raise SpecError(f"params.{k}: source must be one of {', '.join(SOURCES)}")
        note = str(p.get("note", "")).strip()
        if src in ("measured", "assumed") and not note:
            raise SpecError(
                f"params.{k}: a {src} parameter needs a note (measured: its evidence; assumed: why)"
            )
        params[k] = Param(k, p["value"], src, note)
    stop = d.get("stop")
    if stop is not None and not isinstance(stop, dict):
        raise SpecError("[stop] must be a table")
    code_raw = d.get("code", [])
    if not isinstance(code_raw, list) or any(not isinstance(x, str) for x in code_raw):
        raise SpecError("code must be a list of file paths")
    code = [_path(base, x) for x in code_raw]
    for c in code:
        if not c.is_file():
            raise SpecError(f"code file {c} does not exist")
    extra: dict[str, str] = {}
    for k, v in (d.get("case_fields") or {}).items():
        if not _PNAME.match(k):
            raise SpecError(f"case_fields key {k!r}")
        extra[k] = _token(str(v))
    return Spec(
        path=path,
        sha256=hashlib.sha256(raw).hexdigest(),
        case=case,
        form=form,
        stage=stage,
        retrospective=retrospective,
        rule=rule,
        rule_function=rule_function,
        shape=shape,
        scorer=scorer,
        scorer_canary=canary,
        seed=seed,
        n_outer=n_outer,
        chunk=chunk,
        n_basis=n_basis,
        n_units=n_units,
        n_grid=sorted(set(n_grid)),
        workers=workers,
        adapter_path=adapter_path,
        adapter_sha256=adapter_sha,
        builtin=builtin,
        exemplars=exemplars,
        null_source=null_source,
        null_run=null_run,
        floor_runs=floor_runs,
        role_release=role_release,
        effect=dict(effect),
        setby=setby,
        worlds=worlds,
        n_outer_by_variant={k: int(v) for k, v in nbv.items()},
        params=params,
        stop=stop,
        extra=extra,
        code=code,
    )
