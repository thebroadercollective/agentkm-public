"""The population the pass works on, as files, and the run's one configuration file (plan A3.1, A5).

THE EXTRACT (``<run root>/local-only/extract/``): what one read of the clone leaves behind, so that no leg and no
replay touches a database again. :mod:`attrkey.extract` writes it from SQL; :mod:`attrkey.synth` writes a synthetic
one for the dry run and the tests.

  rows-<lang>.jsonl   one foreign row a line (:data:`ROW_KEYS`): row_id, lang, name, value_type, n_facts, dimension,
                      incidence (sorted "entity|document" strings), examples (up to 20 ``{entity, value}``),
                      entity_types (sorted), shared (the English keys on an entity the row is also used on, with
                      the same value type: ``{key_id, n_comparable, n_conflict, table}``; ``table`` = up to five
                      ``{entity, row_value, key_value}``)
  keys.jsonl          one English key a line (:data:`KEY_KEYS`): key_id, name, value_type, n_facts, dimension,
                      examples, entity_types, aliases (``{lang: {n, incidence}}``: how many aliases of that
                      language the key already carries, and where facts of that language already sit under it
                      with an own-script name)

THE CONFIGURATION (``<run root>/config.json``, :class:`RunConfig`): every number the pass and the replay read that
is not fitted from labels. It is written once, before the first leg, and its sha256 is in every stamp. The pack
cap and the leg widths have NO default: a leg refuses without them.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from attrkey import schema as S

ROW_KEYS = (
    "row_id",
    "lang",
    "name",
    "value_type",
    "n_facts",
    "dimension",
    "incidence",
    "examples",
    "entity_types",
    "shared",
)
KEY_KEYS = (
    "key_id",
    "name",
    "value_type",
    "n_facts",
    "dimension",
    "examples",
    "entity_types",
    "aliases",
)
SHARED_KEYS = ("key_id", "n_comparable", "n_conflict", "table")
CONFIG_VERSION = "attrkey-config-1"


class PopulationError(ValueError):
    """An extract or a configuration the kit cannot use. Nothing is repaired or defaulted."""


@dataclass(frozen=True)
class RunConfig:
    """``seed``: the one seed of splits, orders and ids. ``mass_min`` / ``gap``: M1's label-mass minimum and gap.
    ``pack_confidence``: the confidence a pack verdict needs. ``cosine_floor``: the pack pre-filter's floor.
    ``cosine_arm``: the report-only cosine arm's threshold. ``pack_cap``: rows a language the pack leg reads, in
    hash order (None until the 50-pair pilot has measured the throughput: the pack leg then refuses)."""

    seed: str
    mass_min: float
    gap: float
    pack_confidence: float
    cosine_floor: float
    cosine_arm: float
    pack_cap: Mapping[str, int] | None = None
    alias_cap: int = 3
    langs: tuple[str, ...] = S.LANGS
    embed_batch: int = 256
    version: str = field(default=CONFIG_VERSION)

    def text(self) -> str:
        d = asdict(self)
        d["langs"] = list(self.langs)
        d["pack_cap"] = dict(self.pack_cap) if self.pack_cap is not None else None
        return json.dumps(d, ensure_ascii=False, sort_keys=True, indent=1) + "\n"

    def sha256(self) -> str:
        return S.sha256_text(self.text())


def config_path(root: Path) -> Path:
    return root / "config.json"


def load_config(root: Path) -> RunConfig:
    path = config_path(root)
    if not path.is_file():
        raise PopulationError(f"{path}: the run has no configuration (attrkey init writes it)")
    d = json.loads(path.read_text(encoding="utf-8"))
    if d.get("version") != CONFIG_VERSION:
        raise PopulationError(f"{path}: version {d.get('version')!r} is not {CONFIG_VERSION}")
    try:
        cfg = RunConfig(**{**d, "langs": tuple(d["langs"])})
    except (TypeError, KeyError) as exc:
        raise PopulationError(f"{path}: not a configuration of this kit ({exc})") from exc
    if cfg.text() != path.read_text(encoding="utf-8"):
        raise PopulationError(
            f"{path}: not in the kit's own form (edit it only through attrkey init)"
        )
    if not cfg.seed or any(lang not in S.LANGS for lang in cfg.langs):
        raise PopulationError(f"{path}: an empty seed or an unknown language")
    for name in ("mass_min", "gap", "pack_confidence", "cosine_floor", "cosine_arm"):
        v = getattr(cfg, name)
        if isinstance(v, bool) or not isinstance(v, int | float) or not 0.0 <= v <= 1.0:
            raise PopulationError(f"{path}: {name} must be a number between 0 and 1")
    return cfg


def write_config(root: Path, cfg: RunConfig) -> Path:
    """Write the configuration once. A second write with other content refuses: the pass has one configuration."""
    path = config_path(root)
    if path.exists() and path.read_text(encoding="utf-8") != cfg.text():
        raise PopulationError(f"{path}: a different configuration is already written for this run")
    root.mkdir(parents=True, exist_ok=True)
    path.write_text(cfg.text(), encoding="utf-8")
    return path


def set_pack_cap(root: Path, cap: Mapping[str, int]) -> RunConfig:
    """Add the pack cap to a configuration that has none (it is measured by the 50-pair pilot, after the other
    legs). Once written it never moves: the covered rows are a seeded sample fixed before the leg starts."""
    old = load_config(root)
    if old.pack_cap is not None:
        raise PopulationError(
            "the pack cap is already written; it is fixed before the pack leg and never moved"
        )
    if set(cap) != set(old.langs) or any(
        isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in cap.values()
    ):
        raise PopulationError(
            f"the pack cap needs one whole number of rows for each of {old.langs}"
        )
    new = RunConfig(**{**asdict(old), "langs": old.langs, "pack_cap": dict(sorted(cap.items()))})
    config_path(root).write_text(new.text(), encoding="utf-8")
    return new


# ------------------------------------------------------------------------------------------------ the extract
def extract_dir(root: Path) -> Path:
    return root / "local-only" / "extract"


def rows_path(root: Path, lang: str) -> Path:
    return extract_dir(root) / f"rows-{lang}.jsonl"


def keys_path(root: Path) -> Path:
    return extract_dir(root) / "keys.jsonl"


def _lines(path: Path) -> list[dict]:
    if not path.is_file():
        raise PopulationError(f"{path}: missing (the extract is not complete)")
    return [json.loads(ln) for ln in S.split_lines(path.read_text(encoding="utf-8")) if ln.strip()]


def _check(what: str, rec: Any, keys: tuple[str, ...]) -> None:
    if not isinstance(rec, dict) or tuple(rec) != keys:
        raise PopulationError(f"{what}: keys must be exactly {keys} in that order")


def check_row(rec: Any, lang: str) -> None:
    _check("extract row", rec, ROW_KEYS)
    if rec["lang"] != lang:
        raise PopulationError(f"extract row: language {rec['lang']!r} in the file of {lang}")
    if not rec["name"] or not isinstance(rec["n_facts"], int) or rec["n_facts"] < 1:
        raise PopulationError("extract row: a name and at least one fact are required")
    if not 1 <= len(rec["examples"]) <= S.PANEL_EXAMPLES:
        raise PopulationError(f"extract row: 1 to {S.PANEL_EXAMPLES} example facts are required")
    for sh in rec["shared"]:
        _check("extract row.shared", sh, SHARED_KEYS)


def check_key(rec: Any) -> None:
    _check("extract key", rec, KEY_KEYS)
    if not rec["name"] or not 1 <= len(rec["examples"]) <= S.PANEL_EXAMPLES:
        raise PopulationError("extract key: a name and 1 to 20 example facts are required")


def load_rows(root: Path, lang: str) -> list[dict]:
    """The rows of a language in id order (the file's own order is never relied on)."""
    rows = _lines(rows_path(root, lang))
    for r in rows:
        check_row(r, lang)
    if len({r["row_id"] for r in rows}) != len(rows):
        raise PopulationError(f"extract rows of {lang}: a row id repeats")
    return sorted(rows, key=lambda r: r["row_id"])


def load_keys(root: Path) -> dict[str, dict]:
    keys = _lines(keys_path(root))
    for k in keys:
        check_key(k)
    out = {k["key_id"]: k for k in keys}
    if len(out) != len(keys):
        raise PopulationError("extract keys: a key id repeats")
    return dict(sorted(out.items()))


def write_extract(
    root: Path, rows: Mapping[str, Iterable[dict]], keys: Iterable[dict]
) -> dict[str, str]:
    """Write an extract in id order; returns ``{file name: sha256}``."""
    extract_dir(root).mkdir(parents=True, exist_ok=True)
    out: dict[str, str] = {}
    for lang, recs in rows.items():
        recs = sorted(recs, key=lambda r: r["row_id"])
        for r in recs:
            check_row(r, lang)
        text = S.lines_text(recs)
        rows_path(root, lang).write_text(text, encoding="utf-8")
        out[rows_path(root, lang).name] = S.sha256_text(text)
    key_recs = sorted(keys, key=lambda k: k["key_id"])
    for k in key_recs:
        check_key(k)
    text = S.lines_text(key_recs)
    keys_path(root).write_text(text, encoding="utf-8")
    out[keys_path(root).name] = S.sha256_text(text)
    return out


def pack_order(seed: str, row_ids: Iterable[str]) -> list[str]:
    """The hash order in which the pack leg takes rows: its cap covers the first R, a seeded sample of every
    split (plan A3.5)."""
    return sorted(row_ids, key=lambda r: (S.unit_interval(seed, "pack", r), r))


def side(rec: Mapping[str, Any], language: str, n: int) -> dict[str, Any]:
    """One side of a pair in the shape a labeller reads (:data:`attrkey.schema.SIDE_KEYS`), with up to n example
    facts."""
    return {
        "name": rec["name"],
        "language": language,
        "value_type": rec["value_type"],
        "dimension": rec["dimension"],
        "examples": [{"entity": e["entity"], "value": e["value"]} for e in rec["examples"][:n]],
    }
