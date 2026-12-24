"""THE DRAWS: which pairs a label round reads, in which order (plan B1, B2, S4.4).

ONE ORDER. Every pair has one seeded random number (:func:`attrkey.schema.pair_prn`); every draw is "the first n
in that order" of some accept list. Two methods that accept the same pair therefore meet it at the same place,
and a later step labels only the pairs earlier steps did not.

THE DRAWS OF A LANGUAGE, in the order they may be made:
  fit          80 pairs of FIT rows that M1 accepts at some threshold the fit could lead to, spread over the d3
               CONTEXT score bands (16 a band; a band that is short gives its places to the pairs left, in the
               one order)
  check        each method's first 40 accepts among CHECK rows at its operating point; needs the fit
  guardcheck   20 pairs of CHECK rows a model accepted and a guard vetoed or held; needs the fit
  -- the freeze (:func:`attrkey.scorer.freeze`): the accept lists, the chain's order; nothing moves after it --
  tail1 / short_tail, head     a step's first reading: the method's first 388 HELD tail accepts (or all of a
               short tail) and its HELD head accepts (all, or the first 388 of 776 or more)
  tail2, head2 a step's top-up: the next 388

WHAT A DRAW REFUSES (each is a rule of the plan, not a convenience):
  * a tuning draw that would hold a HELD row, or be made after the freeze;
  * a step's draw before the freeze, or when the table or the configuration no longer give the frozen accept list;
  * a second, different draw under a name that exists (a draw is made once; asking again returns the same stamp).
A pair is ISSUED ONCE: a draw leaves out every pair an earlier draw of the language holds, labelled or not yet.
THE DOOR for a step's draw is :func:`attrkey.scorer.draw_step`, which also enforces the chain's stop rule;
:func:`draw_step` here is what it calls.
A draw file holds names and values: ``local-only/`` only. Its stamp (counts and hashes) is committed.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from attrkey import methods as M
from attrkey import population as P
from attrkey import rule as R
from attrkey import schema as S
from attrkey.legs import counts_dir, write_counts
from attrkey.table import Pair, Table, load

FIT_BAND_QUOTA = R.FIT_PAIRS // len(R.FIT_BANDS)


class DrawRefused(RuntimeError):
    """The draw may not be made (see the module text)."""


# ------------------------------------------------------------------------------------------------ order, config
def ordered(seed: str, pairs: Iterable[Pair]) -> list[Pair]:
    """The pairs in the one seeded order (ties, which a 52-bit number makes all but impossible, go by pair id)."""
    return sorted(set(pairs), key=lambda p: (S.pair_prn(seed, *p), S.pair_id(seed, *p)))


def method_config(cfg: P.RunConfig, threshold: float | None) -> M.MethodConfig:
    return M.MethodConfig(
        threshold=threshold,
        mass_min=cfg.mass_min,
        gap=cfg.gap,
        pack_confidence=cfg.pack_confidence,
        cosine_arm=cfg.cosine_arm,
        alias_cap=cfg.alias_cap,
    )


def read_counts(root: Path, name: str) -> dict[str, Any] | None:
    path = counts_dir(root) / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def fit_result(root: Path, lang: str) -> dict[str, Any]:
    got = read_counts(root, f"fit-{lang}")
    if got is None:
        raise DrawRefused(f"{lang}: the fit has not been made (its FIT labels are scored first)")
    return got


def operating_replay(root: Path, lang: str, table: Table | None = None) -> tuple[Table, M.Replay]:
    """The replay at the language's operating point: the fitted d3 threshold plus the margin (None when the fit
    found no threshold: M1, M2 and M4 then accept nothing)."""
    table = table if table is not None else load(root, lang)
    return table, M.replay(
        table, method_config(P.load_config(root), fit_result(root, lang)["operating"])
    )


# ------------------------------------------------------------------------------------------------ accept lists
def accept_text(table: Table, seed: str, pairs: Iterable[Pair]) -> str:
    """A method's accept list in the one order, as the frozen file's exact text."""
    return S.lines_text(
        {
            "order": i,
            "pair_id": S.pair_id(seed, *p),
            "row_id": p[0],
            "key_id": p[1],
            "split": table.rows[p[0]]["split"],
            "stratum": table.rows[p[0]]["stratum"],
        }
        for i, p in enumerate(ordered(seed, pairs))
    )


def accepts_path(root: Path, lang: str, method: str) -> Path:
    return root / "local-only" / "accepts" / f"{lang}-{method}.jsonl"


def held(table: Table, seed: str, pairs: Iterable[Pair], stratum: str) -> list[Pair]:
    rows = table.rows
    return ordered(
        seed,
        (
            p
            for p in pairs
            if rows[p[0]]["split"] == S.SPLIT_HELD and rows[p[0]]["stratum"] == stratum
        ),
    )


def step_blocks(table: Table, seed: str, accepts: Iterable[Pair]) -> dict[str, list[Pair]]:
    """A method's step sample by draw stage (an empty list = that draw does not exist for this method)."""
    accepts = list(accepts)
    tail, head = (
        held(table, seed, accepts, S.STRATUM_TAIL),
        held(table, seed, accepts, S.STRATUM_HEAD),
    )
    t1, t2 = R.tail_blocks(len(tail))
    h1, h2 = R.head_blocks(len(head))
    short = 0 < t1 < R.TAIL_N
    return {
        "tail1": [] if short else tail[:t1],
        "short_tail": tail[:t1] if short else [],
        "tail2": tail[t1 : t1 + t2],
        "head": head[:h1],
        "head2": head[h1 : h1 + h2],
    }


# ------------------------------------------------------------------------------------------------ writing a draw
def issued_ids(root: Path, lang: str, *, but: str | None = None) -> set[str]:
    """Pairs of the language that some draw file under the run root already holds, labelled or not. A pair is
    issued ONCE: two draws made before either comes back (check and guardcheck, say) never share a pair, so no
    pair can ever get two labels."""
    out: set[str] = set()
    for path in sorted((root / "local-only" / "draws").glob("*.jsonl")):
        name = path.name.removesuffix(".jsonl")
        if name.endswith(".members") or name.split("-")[1] != lang or name == but:
            continue
        for ln in S.split_lines(path.read_text(encoding="utf-8")):
            out.add(json.loads(ln)["pair_id"])
    return out


def unit(table: Table, seed: str, pair: Pair, order: int) -> dict[str, Any]:
    row, key = table.rows[pair[0]], table.keys[pair[1]]
    lang_name, en = S.LANGUAGE_NAMES[table.lang], S.LANGUAGE_NAMES["en"]
    return {
        "pair_id": S.pair_id(seed, *pair),
        "lang": table.lang,
        "order": order,
        "foreign": P.side(row, lang_name, S.UNIT_EXAMPLES),
        "key": P.side(key, en, S.UNIT_EXAMPLES),
        "foreign_full": P.side(row, lang_name, S.PANEL_EXAMPLES),
        "key_full": P.side(key, en, S.PANEL_EXAMPLES),
    }


def write_draw(  # noqa: PLR0913 - a draw's whole identity is its arguments
    root: Path,
    table: Table,
    stage: str,
    sample: Sequence[Pair],
    *,
    method: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Write one draw: its unit file (only the pairs of ``sample`` that no earlier draw holds), its members
    file (the whole sample, for the scorer) and its stamp. Returns the stamp."""
    cfg = P.load_config(root)
    lang = table.lang
    name = S.draw_name(stage, lang, method)
    stamp_file = counts_dir(root) / f"draw-{name}.json"
    if stamp_file.is_file():
        return json.loads(stamp_file.read_text(encoding="utf-8"))
    frozen = read_counts(root, f"frozen-{lang}")
    splits = {table.rows[r]["split"] for r, _ in sample}
    if stage in S.TUNING_STAGES:
        want = S.SPLIT_FIT if stage == "fit" else S.SPLIT_CHECK
        if splits - {want}:
            raise DrawRefused(
                f"{name}: a tuning draw may hold {want} rows only (it holds {sorted(splits)})"
            )
        if frozen is not None:
            raise DrawRefused(
                f"{name}: the accept lists of {lang} are frozen; no tuning draw is made after that"
            )
    else:
        if splits - {S.SPLIT_HELD}:
            raise DrawRefused(f"{name}: a step's draw may hold HELD rows only")
        if frozen is None:
            raise DrawRefused(
                f"{name}: a step's draw needs the freeze (the fit, the check and the chain's order)"
            )
    # not its own file: a run that died between the unit file and the stamp is simply made again, the same
    done = issued_ids(root, lang, but=name)
    ids = [S.pair_id(cfg.seed, *p) for p in sample]
    new = [p for p, i in zip(sample, ids, strict=True) if i not in done]
    text = S.lines_text(unit(table, cfg.seed, p, n) for n, p in enumerate(new))
    members = S.lines_text(
        {
            "order": n,
            "pair_id": i,
            "row_id": p[0],
            "key_id": p[1],
            "stratum": table.rows[p[0]]["stratum"],
            "new": i not in done,
        }
        for n, (p, i) in enumerate(zip(sample, ids, strict=True))
    )
    stamp = S.draw_stamp(
        name,
        text,
        extra={
            "lang": lang,
            "stage": stage,
            "method": method,
            "n_sample": len(sample),
            "members_sha256": S.sha256_text(members),
            "config_sha256": cfg.sha256(),
            **(extra or {}),
        },
    )
    for rel, body in ((S.draw_path(name), text), (S.members_path(name), members)):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    write_counts(root, f"draw-{name}", stamp)
    return stamp


def members(root: Path, name: str) -> list[dict[str, Any]]:
    path = root / S.members_path(name)
    if not path.is_file():
        raise DrawRefused(f"the draw {name} has not been made")
    return [json.loads(ln) for ln in S.split_lines(path.read_text(encoding="utf-8"))]


# ------------------------------------------------------------------------------------------------ the tuning draws
def band_of(p: float) -> int | None:
    return next((i for i, (lo, hi) in enumerate(R.FIT_BANDS) if lo <= p < hi), None)


def fit_pool(table: Table, cfg: P.RunConfig) -> set[Pair]:
    """Every pair M1 finally accepts at any threshold of the grid or any operating point above it. The union, not
    the accepts at the lowest threshold: G7 and the set guards are read AT the threshold, so a pair that is one of
    "several" at 0.50 (and so not an accept there) can be the row's only accept at 0.85."""
    thresholds = sorted({*R.GRID, *(round(g + R.MARGIN, 2) for g in R.GRID)})
    return {p for t in thresholds for p in M.replay(table, method_config(cfg, t)).accepts["M1"]}


def fit_sample(table: Table, cfg: P.RunConfig) -> list[Pair]:
    """FIT's pairs: among FIT rows, every pair M1 accepts at SOME threshold the fit could lead to, spread over the
    score bands."""
    sig = table.signal()
    fit_rows = (p for p in fit_pool(table, cfg) if table.rows[p[0]]["split"] == S.SPLIT_FIT)
    pool = ordered(cfg.seed, fit_rows)
    taken: list[Pair] = []
    per_band = dict.fromkeys(range(len(R.FIT_BANDS)), 0)
    for p in pool:
        b = band_of(sig[p]["context"]["p"])
        if b is not None and per_band[b] < FIT_BAND_QUOTA:
            per_band[b] += 1
            taken.append(p)
    chosen = set(taken)
    rest = [p for p in pool if p not in chosen][: R.FIT_PAIRS - len(taken)]
    return ordered(cfg.seed, taken + rest)


def draw_fit(root: Path, lang: str) -> dict[str, Any]:
    table, cfg = load(root, lang), P.load_config(root)
    return write_draw(root, table, "fit", fit_sample(table, cfg))


def check_sample(table: Table, rep: M.Replay, seed: str) -> dict[str, list[Pair]]:
    """method -> its first 40 accepts among CHECK rows, in the one order."""
    rows = table.rows
    return {
        m: ordered(seed, (p for p in rep.accepts[m] if rows[p[0]]["split"] == S.SPLIT_CHECK))[
            : R.CHECK_PER_METHOD
        ]
        for m in R.METHODS
    }


def draw_check(root: Path, lang: str) -> dict[str, Any]:
    cfg = P.load_config(root)
    table, rep = operating_replay(root, lang)
    per = check_sample(table, rep, cfg.seed)
    union = ordered(cfg.seed, (p for pairs in per.values() for p in pairs))
    return write_draw(
        root, table, "check", union, extra={"per_method": {m: len(v) for m, v in per.items()}}
    )


def guardcheck_sample(table: Table, rep: M.Replay, seed: str) -> list[Pair]:
    rows = table.rows
    pool = {p for m in M.MODEL_METHODS for p in (*rep.vetoes[m], *rep.holds[m])}
    return ordered(seed, (p for p in pool if rows[p[0]]["split"] == S.SPLIT_CHECK))[
        : R.GUARD_CHECK_PAIRS
    ]


def draw_guardcheck(root: Path, lang: str) -> dict[str, Any]:
    cfg = P.load_config(root)
    table, rep = operating_replay(root, lang)
    return write_draw(root, table, "guardcheck", guardcheck_sample(table, rep, cfg.seed))


# ------------------------------------------------------------------------------------------------ a step's draws
def frozen_replay(root: Path, lang: str) -> tuple[Table, M.Replay, dict[str, Any]]:
    """The operating replay, refused unless it still gives the accept lists the freeze recorded."""
    frozen = read_counts(root, f"frozen-{lang}")
    if frozen is None:
        raise DrawRefused(f"{lang}: nothing is frozen yet")
    cfg = P.load_config(root)
    table, rep = operating_replay(root, lang)
    for m in R.METHODS:
        if (
            S.sha256_text(accept_text(table, cfg.seed, rep.accepts[m]))
            != frozen["accepts_sha256"][m]
        ):
            raise DrawRefused(
                f"{lang} {m}: the table, the fit or the configuration changed after the freeze; the frozen accept "
                "list is the only one a step may read"
            )
    return table, rep, frozen


def draw_step(root: Path, lang: str, method: str, stage: str) -> dict[str, Any]:
    if stage not in S.STEP_STAGES or method not in R.METHODS:
        raise DrawRefused(f"{stage!r} is not a step's draw, or {method!r} is not a method")
    cfg = P.load_config(root)
    table, rep, frozen = frozen_replay(root, lang)
    if method not in frozen["order"]:
        raise DrawRefused(f"{lang}: {method} is not in the frozen chain ({frozen['order']})")
    sample = step_blocks(table, cfg.seed, rep.accepts[method])[stage]
    if not sample:
        raise DrawRefused(f"{lang} {method}: this method has no {stage} draw")
    return write_draw(
        root, table, stage, sample, method=method, extra={"frozen_sha256": frozen["sha256"]}
    )
