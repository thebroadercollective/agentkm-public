"""THE MODEL LEGS of the pass and the assembly of the signal table (plan A3.2 to A3.5, A5, A7).

Four legs a language, each on the injected :class:`attrkey.planes.Planes` (a stub in the tests and the dry run; the
real plane only through :mod:`attrkey.bind`):

  propose     one chat call a row on the generation engine: an English name for the row (a recorded suggestion)
  shortlist   the text embedder, ONE request in flight (PLANE.11): key names, row names, proposals; then, with no
              model, the cosine top 5 of each route and the keys on a shared entity
  d3          two decide() calls a row: one yes / no question a candidate key, by NAMES and by CONTEXT
  pack        for the first R rows in hash order: the three candidates nearest by cosine, each read three times as
              filed and once with the sides swapped, on the adjudication engine at the certified root

ONE RUNNER (:func:`run_leg`) for all four:
  * ``km.common.bounded_run`` at a width the operator states: no default. A width above the running dispatcher's
    cap for that engine is refused (d3: by the decide resolver itself); the embedder's leg is serial by rule.
  * every unit's row is appended to ``local-only/legs/<leg>-<lang>.jsonl`` in submission order; a unit with a
    non-error row is never sent again, so a leg resumes where it stopped; an errored unit is retried.
  * THE IDENTITY BRACKET. The engine's serve identity is read before the first call and after the last. Unreadable
    at the start: REFUSED, no call. Moved or unreadable at the end: the session is VOID and its rows are not read
    again. A later session whose engine is not the one the leg began under is REFUSED (plan A7: a build move
    before tag 1 means the leg is redone for the whole population: ``restart=True`` voids what was recorded).
  * THE BASIS. Every session records the sha256 of what the leg computes from (the population files, the earlier
    legs' outputs it reads, its wording, its cap). A session on another basis is REFUSED like a session on another
    engine, and the table is not assembled from a leg whose basis is no longer the current one: when a leg is
    redone, every leg behind it is redone too (plan A7), never patched.
  * :data:`PLANE_DOWN_STREAK` calls in a row that the plane did not answer at all stop the leg (the plane is down,
    not the rows): INTERRUPTED, resume later.
  * open and close lines, counts and identities only, go to ``<run root>/legs.jsonl``.

:func:`assemble` joins the legs into the table (:mod:`attrkey.table`) and refuses unless every leg of the language
closed whole on one identity, the three embedded sets on the SAME one. A row a leg could not read after its retries stays in the table without that reading
and no method accepts it; such rows are counted.

No live call was made in building this module: BG.15's live-to-first-call check on a throwaway run root is owed
to the controller's run (plan step 5).
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np

from attrkey import guards as G
from attrkey import population as P
from attrkey import schema as S
from attrkey import table as T
from attrkey.planes import Planes
from km.common.bounded_run import bounded_run
from km.common.config import decide_same_model
from km.common.jsonl import append_jsonl_lines

EXIT_OK, EXIT_VOID, EXIT_REFUSED, EXIT_INTERRUPTED = 0, 3, 4, 5
PLANE_DOWN_STREAK = 8
LEGS = ("propose", "shortlist", "d3", "pack")
ENGINE_OF = {"propose": "propose", "shortlist": "embed", "d3": "decide", "pack": "judge"}
#: keys a row may bring to the shortlist by the shared-entity route (the nearest by cosine are kept)
SHARED_MAX = 10
PACK_TOP = 3
#: rows scored against the key pool in one matrix product
SCORE_CHUNK = 256
PACK_REPLICATES = 3
PROPOSE_TOKENS, PACK_TOKENS = 48, 200
D3_EXAMPLES, PROPOSE_EXAMPLES, PACK_EXAMPLES = 3, 3, 5


class LegRefused(RuntimeError):
    """The leg may not start (exit 4). No call was made."""


class LegVoid(RuntimeError):
    """The engine's identity moved or could not be read at the end (exit 3). The session's rows are void."""


class PlaneDown(RuntimeError):
    """The plane stopped answering (exit 5). Resume once it answers."""


# ------------------------------------------------------------------------------------------------ the prompts
PROPOSE_SYSTEM = (
    "You translate property names (attributes of technical or contractual items) into English. You are given one "
    "name as a document writes it, its language, its value type and up to three example values. Give the standard "
    "short English name of the SAME property: a noun phrase, lower case, no article, no explanation. Keep every "
    "qualifier (maximum, rated, inlet, net, start ...). Answer with the name only, on one line. If you cannot "
    "tell, answer with the single word: unknown"
)
NAMES_TEMPLATE = (
    "The state gives the name of a property (an attribute of a technical or contractual item) as a document writes "
    'it, and the language of that name. Is it the SAME property as the English property name "{key}"? Answer yes '
    "only if a fact recorded under one name could be recorded under the other with no change of meaning. A broader, "
    "narrower or merely related property is NOT the same (for example a maximum value against a working value, an "
    "inlet against an outlet, a start against an end)."
)
CONTEXT_TEMPLATE = (
    "The state gives a property (an attribute of a technical or contractual item) as a document writes it: its "
    "name, the language of that name, its value type, the physical dimension of its values where they have one, "
    'and example values. Is it the SAME property as the English property "{key}" (value type: {value_type}; '
    "dimension: {dimension}; example values: {values})? Answer yes only if a fact recorded under one could be "
    "recorded under the other with no change of meaning. A broader, narrower or merely related property is NOT the "
    "same (for example a maximum value against a working value, an inlet against an outlet, a start against an "
    "end)."
)
PACK_SYSTEM = (
    "You decide whether two property names of a knowledge base are the SAME property. Property A and property B "
    "are attributes of technical or contractual items; each comes with its name, the language of the name, its "
    "value type, the physical dimension of its values where they have one, and example facts (an item and its "
    "value). Where both are recorded on one item, a table shows the two values side by side. They are the same "
    "property only if every fact recorded under one could be recorded under the other with no change of meaning. "
    "A broader, narrower or merely related property is different (a maximum against a working value, an inlet "
    "against an outlet, a start against an end, a rated against a measured value). If the evidence does not let "
    'you tell, say unsure. Output JSON only: {"verdict": "same" | "different" | "unsure", "confidence": a number '
    'from 0 to 1, "reason": one short sentence}.'
)
QUESTION_IDS = {"names": "attrkey.names.v1", "context": "attrkey.context.v1"}


def prompt_shas() -> dict[str, str]:
    """The sha256 of every prompt and question wording of the pass: what a certificate would bind (plan S2)."""
    return {
        "propose": S.sha256_text(PROPOSE_SYSTEM),
        QUESTION_IDS["names"]: S.sha256_text(NAMES_TEMPLATE),
        QUESTION_IDS["context"]: S.sha256_text(CONTEXT_TEMPLATE),
        "pack": S.sha256_text(PACK_SYSTEM),
    }


# ------------------------------------------------------------------------------------------------ files
def legs_dir(root: Path) -> Path:
    return root / "local-only" / "legs"


def leg_path(root: Path, leg: str, lang: str) -> Path:
    return legs_dir(root) / f"{leg}-{lang}.jsonl"


def log_path(root: Path) -> Path:
    return root / "legs.jsonl"


def counts_dir(root: Path) -> Path:
    return root / "counts"


def write_counts(root: Path, name: str, obj: Mapping[str, Any]) -> Path:
    """One committed counts file: sorted keys, one key a line, no text of the store."""
    counts_dir(root).mkdir(parents=True, exist_ok=True)
    path = counts_dir(root) / f"{name}.json"
    path.write_text(
        json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8"
    )
    return path


def _read(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(ln) for ln in S.split_lines(path.read_text(encoding="utf-8")) if ln.strip()]


def leg_log(root: Path, leg: str, lang: str) -> list[dict]:
    return [e for e in _read(log_path(root)) if e["leg"] == leg and e["lang"] == lang]


def void_sessions(log: Sequence[Mapping[str, Any]]) -> set[str]:
    return {
        e["session"] for e in log if e["event"] == "void" or (e["event"] == "close" and e["void"])
    }


def read_leg(root: Path, leg: str, lang: str) -> dict[str, dict]:
    """unit id -> its last NON-ERROR row from a session that is not void."""
    void = void_sessions(leg_log(root, leg, lang))
    out: dict[str, dict] = {}
    for row in _read(leg_path(root, leg, lang)):
        if row["session"] not in void and "error" not in row:
            out[row["unit_id"]] = row
    return out


def leg_errors(root: Path, leg: str, lang: str) -> set[str]:
    """Units whose only rows in valid sessions are error rows."""
    void = void_sessions(leg_log(root, leg, lang))
    seen = {r["unit_id"] for r in _read(leg_path(root, leg, lang)) if r["session"] not in void}
    return seen - set(read_leg(root, leg, lang))


# ------------------------------------------------------------------------------------------------ the runner
@contextmanager
def engine_bracket(planes: Planes, engine: str) -> Iterator[dict[str, Any]]:
    """The identity of one engine at both ends of a session. Yields ``{"start": ..., "end": None}``; ``end`` is
    set on a clean exit. Raises :class:`LegRefused` before the first call, :class:`LegVoid` after the last."""
    holder: dict[str, Any] = {"start": None, "end": None}
    if engine == "decide":
        plane = planes.decide
        try:
            with plane.bracket() as reading:
                holder["start"] = reading.start.pinned()
                yield holder
            end = reading.end
            holder["end"] = end.pinned() if end is not None else None
        except plane.identity_error as exc:
            raise LegVoid("d3 is not the pinned serve, or it moved during the leg") from exc
        # EVAL.34 (owner R-146-32): only a root or setting move voids d3's leg; an engine-build move is report-only
        # (both ends keep their whole identity in the leg log)
        if not decide_same_model(holder["end"], holder["start"]):
            raise LegVoid("d3's identity at the end is not its identity at the start")
        return
    start = planes.identity(engine)
    if start is None:
        raise LegRefused(f"the identity of the {engine} engine cannot be read: no call is made")
    holder["start"] = start
    yield holder
    holder["end"] = planes.identity(engine)
    if holder["end"] != start:
        raise LegVoid(
            f"the {engine} engine's identity moved, or could not be read, at the end of the leg"
        )


def resolve_width(
    planes: Planes, engine: str, k: int | None, *, allow_fallback_cap: bool = False
) -> tuple[int, str]:
    """The width a leg runs at. No default: the operator states it. Above the cap: refused. A cap that is only a
    FALLBACK (the dispatcher did not answer, or does not serve the engine) is refused as well, unless the operator
    says so: a fallback is not a reading of the engine."""
    if engine == "embed":
        return 1, "one request in flight by rule (PLANE.11)"
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise LegRefused(
            f"the {engine} leg needs an explicit width (a whole number of 1 or more); there is no default"
        )
    try:
        cap = planes.decide.width(k) if engine == "decide" else planes.cap(engine)
    except (
        Exception
    ) as exc:  # the decide resolver refuses a width above its cap with its own error class
        why = f"{type(exc).__name__}: {exc}"
        raise LegRefused(f"the {engine} engine's width resolver refused width {k}: {why}") from exc
    if cap.source == "fallback" and not allow_fallback_cap:
        raise LegRefused(
            f"the {engine} engine's cap could not be read from the dispatcher (a fallback of {cap.k}); the leg runs "
            "on a fallback cap only when told to (--allow-fallback-cap)"
        )
    if engine == "decide":
        if cap.k != k:
            raise LegRefused(f"the decide resolver gave width {cap.k}, not the {k} asked for")
        return k, f"asked {k}; resolver: {cap.source}"
    if k > cap.k:
        raise LegRefused(f"width {k} is above the {engine} engine's cap of {cap.k} ({cap.source})")
    return k, f"asked {k}; cap {cap.k} ({cap.source})"


def _log(root: Path, line: Mapping[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    append_jsonl_lines(log_path(root), [json.dumps(line, ensure_ascii=False, sort_keys=True)])


def run_leg(  # noqa: PLR0913 - the leg's whole contract is its argument list
    root: Path,
    leg: str,
    lang: str,
    units: Sequence[Mapping[str, Any]],
    fn: Callable[[Mapping[str, Any]], dict[str, Any]],
    *,
    planes: Planes,
    k: int | None,
    basis: str,
    restart: bool = False,
    stamp: Mapping[str, Any] | None = None,
    allow_fallback_cap: bool = False,
) -> dict[str, Any]:
    """Run one leg's units and return its close line. See the module text for the rules. ``basis`` is the sha256
    of everything the leg's rows are computed FROM (:func:`basis_of`): a session never adds rows to a leg begun
    on another basis."""
    engine = ENGINE_OF[leg]
    if len({u["unit_id"] for u in units}) != len(units):
        raise LegRefused(f"{leg} {lang}: a unit id repeats")
    width, width_note = resolve_width(planes, engine, k, allow_fallback_cap=allow_fallback_cap)
    session = uuid.uuid4().hex[:16]
    path = leg_path(root, leg, lang)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()
    streak = [0]

    def unavailable(exc: BaseException) -> bool:
        return isinstance(exc, planes.decide.unavailable_error) or planes.is_unavailable(exc)

    def guarded(unit: Mapping[str, Any]) -> dict[str, Any]:
        try:
            row = fn(unit)
        except Exception as exc:
            with lock:
                streak[0] = streak[0] + 1 if unavailable(exc) else 0
            raise
        with lock:
            streak[0] = 0
        return row

    def append(row: dict[str, Any]) -> None:
        append_jsonl_lines(path, [S.dumps({**row, "session": session})])

    close: dict[str, Any] = {
        "event": "close",
        "leg": leg,
        "lang": lang,
        "session": session,
        "engine": engine,
        "basis": basis,
        "units": len(units),
        "width": width,
        "width_note": width_note,
        "identity_start": None,
        "identity_end": None,
        "void": False,
        "interrupted": False,
        "stop_reason": None,
        "stamp": dict(stamp or {}),
    }
    started = time.monotonic()
    try:
        with engine_bracket(planes, engine) as ident:
            close["identity_start"] = ident["start"]
            log = leg_log(root, leg, lang)
            void = void_sessions(log)
            earlier = [e for e in log if e["event"] == "open" and e["session"] not in void]
            first = earlier[0]["identity_start"] if earlier else None
            moved = bool(earlier) and (
                not decide_same_model(
                    first, ident["start"]
                )  # d3: EVAL.34, the build is report-only
                if engine == "decide"
                else first != ident["start"]
            )
            rebased = bool(earlier) and earlier[0]["basis"] != basis
            if moved or rebased:
                if not restart:
                    what = (
                        f"the {engine} engine is not the one this leg began under"
                        if moved
                        else "what this leg reads (the population, an earlier leg's output, a wording or a cap) is "
                        "not what it began with"
                    )
                    raise LegRefused(
                        f"{leg} {lang}: {what}; the leg is redone for the whole population, never mixed (restart)"
                    )
                for s_id in sorted({e["session"] for e in earlier}):
                    _log(
                        root,
                        {
                            "event": "void",
                            "leg": leg,
                            "lang": lang,
                            "session": s_id,
                            "why": "restart",
                        },
                    )
            _log(root, {**close, "event": "open"})
            done = set(read_leg(root, leg, lang))
            stats = bounded_run(
                units,
                guarded,
                k=width,
                log_append=append,
                decided_ids=lambda: done,
                should_halt=lambda: streak[0] >= PLANE_DOWN_STREAK,
                unit_id=lambda u: str(u["unit_id"]),
            )
            close["stats"] = stats.as_dict()
            close["max_in_flight_at_submit"] = stats.max_in_flight_at_submit
        close["identity_end"] = ident["end"]
    except LegVoid:
        close.update(void=True, stop_reason="identity")
        close["wall_s"] = round(time.monotonic() - started, 1)
        _log(root, close)
        raise
    except LegRefused:
        raise
    except BaseException as exc:
        close.update(interrupted=True, stop_reason=type(exc).__name__)
        close["wall_s"] = round(time.monotonic() - started, 1)
        _log(root, close)
        raise
    close["wall_s"] = round(time.monotonic() - started, 1)
    close["answered"] = len(read_leg(root, leg, lang))
    close["errored"] = len(leg_errors(root, leg, lang))
    if close["stats"]["halted"]:
        close.update(interrupted=True, stop_reason="plane_down")
        _log(root, close)
        raise PlaneDown(
            f"{leg} {lang}: {PLANE_DOWN_STREAK} calls in a row got no answer from the plane; the leg stopped. "
            "Resume once the plane answers"
        )
    _log(root, close)
    return close


def _sha(path: Path) -> str:
    return S.sha256_text(path.read_text(encoding="utf-8")) if path.is_file() else "missing"


def basis_of(root: Path, leg: str, lang: str, texts: Sequence[str] | None = None) -> str:
    """The sha256 of what a leg's rows are computed from. A leg whose basis moved is redone, never resumed:
    propose reads the rows; an embedded set is its strings; d3 and pack read the candidates (and so the proposals
    and the vectors behind them), the rows, the keys and their own wording; pack also its cap and its floor."""
    shas = prompt_shas()
    rows, keys = _sha(P.rows_path(root, lang)), _sha(P.keys_path(root))
    if leg == "propose":
        parts = [rows, shas["propose"]]
    elif leg == "shortlist":
        parts = [S.sha256_text("\x1f".join(texts or [])), str(P.load_config(root).embed_batch)]
    elif leg == "d3":
        names, context = shas[QUESTION_IDS["names"]], shas[QUESTION_IDS["context"]]
        parts = [_sha(candidates_path(root, lang)), rows, keys, names, context]
    else:
        cfg = P.load_config(root)
        cap = (cfg.pack_cap or {}).get(lang)
        parts = [
            _sha(candidates_path(root, lang)),
            rows,
            keys,
            shas["pack"],
            f"{cap}|{cfg.cosine_floor}",
        ]
    return S.sha256_text("\x1f".join([leg, *parts]))


def leg_whole(root: Path, leg: str, lang: str) -> dict[str, Any]:
    """The last close line of a leg, refused unless it ended whole (not void, not interrupted)."""
    closes = [e for e in leg_log(root, leg, lang) if e["event"] == "close"]
    if not closes or closes[-1]["void"] or closes[-1]["interrupted"]:
        raise LegRefused(
            f"the {leg} leg of {lang} has not ended whole (missing, void or interrupted)"
        )
    return closes[-1]


# ------------------------------------------------------------------------------------------------ propose
def clean_proposal(raw: str) -> str | None:
    """The proposal as recorded: its first line, trimmed; None for an empty answer or the word "unknown"."""
    line = (raw or "").strip().split("\n")[0].strip().strip("\"'`.").strip()
    if not line or G.fold(line) == "unknown":
        return None
    return line[:160]


def propose_units(root: Path, lang: str) -> list[dict[str, Any]]:
    return [
        {
            "unit_id": r["row_id"],
            "user": json.dumps(
                {
                    "name": r["name"],
                    "language": S.LANGUAGE_NAMES[lang],
                    "value_type": r["value_type"],
                    "example_values": [e["value"] for e in r["examples"][:PROPOSE_EXAMPLES]],
                },
                ensure_ascii=False,
            ),
        }
        for r in P.load_rows(root, lang)
    ]


def run_propose(
    root: Path,
    lang: str,
    planes: Planes,
    *,
    k: int | None,
    restart: bool = False,
    allow_fallback_cap: bool = False,
) -> dict[str, Any]:
    def fn(unit: Mapping[str, Any]) -> dict[str, Any]:
        messages = [
            {"role": "system", "content": PROPOSE_SYSTEM},
            {"role": "user", "content": unit["user"]},
        ]
        return {"proposal": clean_proposal(planes.propose(messages, PROPOSE_TOKENS))}

    return run_leg(
        root,
        "propose",
        lang,
        propose_units(root, lang),
        fn,
        planes=planes,
        k=k,
        basis=basis_of(root, "propose", lang),
        restart=restart,
        allow_fallback_cap=allow_fallback_cap,
    )


# ------------------------------------------------------------------------------------------------ shortlist
def vec_dir(root: Path) -> Path:
    return legs_dir(root) / "vec"


def _batches(name: str, texts: Sequence[str], size: int) -> list[dict[str, Any]]:
    return [
        {"unit_id": f"{name}-{i // size:06d}", "texts": list(texts[i : i + size])}
        for i in range(0, len(texts), size)
    ]


def embed_sets(root: Path, lang: str) -> dict[str, list[str]]:
    """The three sets of strings a language's shortlist needs, each unique and sorted (so a set's batches are the
    same in every session). The key names are one set for all languages."""
    proposals = {r["proposal"] for r in read_leg(root, "propose", lang).values() if r["proposal"]}
    return {
        "keys": sorted({k["name"] for k in P.load_keys(root).values()}),
        f"rows-{lang}": sorted({r["name"] for r in P.load_rows(root, lang)}),
        f"props-{lang}": sorted(proposals),
    }


def run_embed(root: Path, lang: str, planes: Planes, *, restart: bool = False) -> dict[str, Any]:
    """Embed the three sets; one vector file a batch. The key set is embedded under language ``all``, once."""
    leg_whole(root, "propose", lang)
    cfg = P.load_config(root)
    vec_dir(root).mkdir(parents=True, exist_ok=True)

    def fn(unit: Mapping[str, Any]) -> dict[str, Any]:
        vectors = np.asarray(planes.embed(list(unit["texts"])), dtype=np.float32)
        if vectors.ndim != 2 or vectors.shape[0] != len(unit["texts"]):
            raise ValueError("the embedder did not return one vector a text")
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        if not np.all(np.isfinite(vectors)) or np.any(norms == 0):
            raise ValueError("the embedder returned a zero or non-finite vector")
        np.save(vec_dir(root) / f"{unit['unit_id']}.npy", vectors / norms)
        return {"n": len(unit["texts"]), "dim": int(vectors.shape[1])}

    sets = embed_sets(root, lang)
    out: dict[str, Any] = {}
    for name, texts in sets.items():
        scope = "all" if name == "keys" else lang
        leg = "shortlist"
        units = _batches(name, texts, cfg.embed_batch)
        # the key set and a language's sets share the leg's log under their own language tag
        basis = basis_of(root, "shortlist", lang, texts)
        out[name] = run_leg(
            root,
            leg,
            f"{scope}.{name}",
            units,
            fn,
            planes=planes,
            k=None,
            basis=basis,
            restart=restart,
        )
        if out[name]["errored"]:
            raise LegRefused(
                f"shortlist {lang}: {out[name]['errored']} batch(es) of {name} could not be embedded"
            )
    return out


def embed_identity(root: Path, lang: str) -> dict[str, dict[str, Any]]:
    """The closes of the three embedded sets a language's shortlist reads, refused unless all three were embedded
    under ONE identity. The key set is shared by every language: redone under a new build for one language, it
    must not be paired with another language's row vectors of the old build."""
    closes = {}
    for name in ("keys", f"rows-{lang}", f"props-{lang}"):
        scope = "all" if name == "keys" else lang
        closes[name] = leg_whole(root, "shortlist", f"{scope}.{name}")
    starts = [c["identity_start"] for c in closes.values()]
    if any(s != starts[0] for s in starts):
        raise LegRefused(
            f"shortlist {lang}: the key names, the row names and the proposals were not embedded under one engine "
            "identity; embed this language's sets again (restart) before its shortlist is computed or assembled"
        )
    return closes


def _matrix(root: Path, name: str, texts: Sequence[str], size: int) -> np.ndarray:
    parts = [np.load(vec_dir(root) / f"{u['unit_id']}.npy") for u in _batches(name, texts, size)]
    if not parts:
        return np.zeros((0, 1), dtype=np.float32)
    m = np.vstack(parts)
    if m.shape[0] != len(texts):
        raise LegRefused(
            f"the vectors of {name} do not match its strings (re-run the shortlist leg)"
        )
    return m


def _top(scores: np.ndarray, key_ids: Sequence[str], n: int) -> list[tuple[str, float]]:
    """The n keys with the highest score; a tie goes to the smaller key id (never to array order)."""
    if scores.size == 0:
        return []
    if scores.size <= n:
        idx = np.arange(scores.size)
    else:
        nth = np.partition(scores, scores.size - n)[scores.size - n]  # the n-th largest score
        idx = np.nonzero(scores >= nth)[0]  # every key tied with it is in the running
    ranked = sorted((-float(scores[i]), key_ids[i]) for i in idx)[:n]
    return [(k, -s) for s, k in ranked]


def _row_candidates(
    r: Mapping[str, Any],
    own: np.ndarray,
    prop: np.ndarray | None,
    key_ids: Sequence[str],
    at: Mapping[str, int],
) -> tuple[list[dict[str, Any]], int]:
    """(one row's candidates from its two score vectors, shared-route keys dropped by the cap)."""
    top_own = _top(own, key_ids, T.SHORTLIST_TOP)
    top_prop = _top(prop, key_ids, T.SHORTLIST_TOP) if prop is not None else []
    rank_own = {k: i + 1 for i, (k, _) in enumerate(top_own)}
    rank_prop = {k: i + 1 for i, (k, _) in enumerate(top_prop)}

    def cos(vec: np.ndarray | None, key_id: str) -> float | None:
        return None if vec is None or vec.size == 0 else round(float(vec[at[key_id]]), 6)

    shared = sorted(
        (sh["key_id"] for sh in r["shared"] if sh["key_id"] in at),
        key=lambda k: (-max(cos(own, k) or 0.0, cos(prop, k) or 0.0), k),
    )
    kept = set(shared[:SHARED_MAX])
    cands: list[dict[str, Any]] = []
    for key_id in sorted(set(rank_own) | set(rank_prop) | kept):
        hits = (
            ("own", key_id in rank_own),
            ("prop", key_id in rank_prop),
            ("shared", key_id in kept),
        )
        cands.append(
            {
                "key_id": key_id,
                "routes": [name for name, hit in hits if hit],
                "cos_own": cos(own, key_id),
                "cos_prop": cos(prop, key_id),
                "rank_own": rank_own.get(key_id),
                "rank_prop": rank_prop.get(key_id),
            }
        )
    return cands, max(0, len(shared) - SHARED_MAX)


def compute_shortlist(root: Path, lang: str) -> dict[str, Any]:
    """From the vectors, with no model: each row's candidates. Writes ``shortlist-<lang>.candidates.jsonl`` and
    returns its counts. A name shared by several keys gives each of them the same cosine."""
    cfg = P.load_config(root)
    keys = P.load_keys(root)
    rows = P.load_rows(root, lang)
    embed_identity(root, lang)
    sets = embed_sets(root, lang)
    key_names = sets["keys"]
    name_at = {n: i for i, n in enumerate(key_names)}
    kmat = _matrix(root, "keys", key_names, cfg.embed_batch)
    key_ids = sorted(keys)
    col = np.asarray([name_at[keys[k]["name"]] for k in key_ids], dtype=np.int64)
    kid_mat = kmat[col] if len(key_ids) else kmat
    at = {k: i for i, k in enumerate(key_ids)}
    rmat = _matrix(root, f"rows-{lang}", sets[f"rows-{lang}"], cfg.embed_batch)
    row_at = {n: i for i, n in enumerate(sets[f"rows-{lang}"])}
    pmat = _matrix(root, f"props-{lang}", sets[f"props-{lang}"], cfg.embed_batch)
    prop_at = {n: i for i, n in enumerate(sets[f"props-{lang}"])}
    proposals = {u: r["proposal"] for u, r in read_leg(root, "propose", lang).items()}
    out: list[dict[str, Any]] = []
    n_cand, shared_dropped, no_proposal = 0, 0, 0
    empty = np.zeros(0, dtype=np.float32)
    for start in range(0, len(rows), SCORE_CHUNK):
        chunk = rows[start : start + SCORE_CHUNK]
        own_block = rmat[[row_at[r["name"]] for r in chunk]] @ kid_mat.T if len(key_ids) else None
        texts = [proposals.get(r["row_id"]) for r in chunk]
        with_prop = [i for i, t in enumerate(texts) if t]
        prop_block = (
            pmat[[prop_at[texts[i]] for i in with_prop]] @ kid_mat.T
            if with_prop and len(key_ids)
            else None
        )
        prop_row = {i: n for n, i in enumerate(with_prop)}
        for i, r in enumerate(chunk):
            own = own_block[i] if own_block is not None else empty
            prop = prop_block[prop_row[i]] if prop_block is not None and i in prop_row else None
            no_proposal += prop is None
            cands, dropped = _row_candidates(r, own, prop, key_ids, at)
            shared_dropped += dropped
            n_cand += len(cands)
            out.append({"unit_id": r["row_id"], "candidates": cands})
    text = S.lines_text(out)
    candidates_path(root, lang).write_text(text, encoding="utf-8")
    return {
        "rows": len(rows),
        "candidates": n_cand,
        "rows_without_proposal": int(no_proposal),
        "shared_route_keys_dropped": shared_dropped,
        "sha256": S.sha256_text(text),
    }


def candidates_path(root: Path, lang: str) -> Path:
    return legs_dir(root) / f"shortlist-{lang}.candidates.jsonl"


def load_candidates(root: Path, lang: str) -> dict[str, list[dict[str, Any]]]:
    path = candidates_path(root, lang)
    if not path.is_file():
        raise LegRefused(f"the shortlist of {lang} has not been computed")
    return {r["unit_id"]: r["candidates"] for r in _read(path)}


def best_cosine(c: Mapping[str, Any]) -> float:
    """The larger of a candidate's two cosines (the pack pre-filter's order; plan A3.5)."""
    return max(c["cos_own"] or 0.0, c["cos_prop"] or 0.0)


# ------------------------------------------------------------------------------------------------ d3
def _values(rec: Mapping[str, Any], n: int) -> list[str]:
    return [e["value"] for e in rec["examples"][:n]]


def run_d3(
    root: Path,
    lang: str,
    planes: Planes,
    *,
    k: int | None,
    restart: bool = False,
    allow_fallback_cap: bool = False,
) -> dict[str, Any]:
    keys = P.load_keys(root)
    cands = load_candidates(root, lang)
    plane = planes.decide
    units = [
        {"unit_id": r["row_id"], "row": r}
        for r in P.load_rows(root, lang)
        if cands.get(r["row_id"])
    ]

    def answers(res: Any, key_ids: Sequence[str]) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        for j, key_id in enumerate(key_ids):
            a = res.answers[f"k{j}"]
            if a.p_yes is None or a.label_mass is None:
                raise ValueError("a decide answer without P(yes) or label mass")
            out[key_id] = {"p": float(a.p_yes), "mass": float(a.label_mass)}
        return out

    def fn(unit: Mapping[str, Any]) -> dict[str, Any]:
        r = unit["row"]
        key_ids = [c["key_id"] for c in cands[r["row_id"]]]
        state: dict[str, Any] = {"property_name": r["name"], "language": S.LANGUAGE_NAMES[lang]}
        names_q = {
            f"k{j}": plane.yesno(NAMES_TEMPLATE.format(key=keys[k]["name"]))
            for j, k in enumerate(key_ids)
        }
        names = answers(plane.decide(state, names_q), key_ids)
        state = {
            **state,
            "value_type": r["value_type"],
            "dimension": r["dimension"] or "none",
            "example_values": _values(r, D3_EXAMPLES),
        }
        context_q = {
            f"k{j}": plane.yesno(
                CONTEXT_TEMPLATE.format(
                    key=keys[k]["name"],
                    value_type=keys[k]["value_type"],
                    dimension=keys[k]["dimension"] or "none",
                    values=json.dumps(_values(keys[k], D3_EXAMPLES), ensure_ascii=False),
                )
            )
            for j, k in enumerate(key_ids)
        }
        return {"names": names, "context": answers(plane.decide(state, context_q), key_ids)}

    return run_leg(
        root,
        "d3",
        lang,
        units,
        fn,
        planes=planes,
        k=k,
        basis=basis_of(root, "d3", lang),
        restart=restart,
        allow_fallback_cap=allow_fallback_cap,
        stamp={"questions": QUESTION_IDS},
    )


# ------------------------------------------------------------------------------------------------ pack
def pack_plan(root: Path, lang: str) -> tuple[list[str], dict[str, list[str]]]:
    """(the covered rows, row -> the keys the pack leg reads for it). Row-local and without d3 (plan A3.5)."""
    cfg = P.load_config(root)
    if cfg.pack_cap is None or lang not in cfg.pack_cap:
        raise LegRefused(
            f"the pack leg needs its cap for {lang} in the run's configuration; there is no default"
        )
    cands = load_candidates(root, lang)
    covered = P.pack_order(cfg.seed, (r["row_id"] for r in P.load_rows(root, lang)))[
        : int(cfg.pack_cap[lang])
    ]
    read: dict[str, list[str]] = {}
    for row_id in covered:
        ranked = sorted(cands.get(row_id, []), key=lambda c: (-best_cosine(c), c["key_id"]))[
            :PACK_TOP
        ]
        read[row_id] = [c["key_id"] for c in ranked if best_cosine(c) >= cfg.cosine_floor]
    return covered, read


def pack_side(rec: Mapping[str, Any], language: str) -> dict[str, Any]:
    return P.side(rec, language, PACK_EXAMPLES)


def parse_verdict(raw: str) -> dict[str, Any] | None:
    """A pack reading, or None when the answer is not the closed JSON asked for (then nothing was read: the pair
    cannot be a confident "same")."""
    text = raw or ""
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        got = json.loads(text[i : j + 1])
    except ValueError:
        return None
    if not isinstance(got, dict):
        return None
    verdict, conf = got.get("verdict"), got.get("confidence")
    if verdict not in T.VERDICTS or isinstance(conf, bool) or not isinstance(conf, int | float):
        return None
    if not 0.0 <= float(conf) <= 1.0:
        return None
    return {"verdict": verdict, "confidence": float(conf)}


def run_pack(
    root: Path,
    lang: str,
    planes: Planes,
    *,
    k: int | None,
    restart: bool = False,
    allow_fallback_cap: bool = False,
) -> dict[str, Any]:
    door = planes.door()
    if not door.ok:
        raise LegRefused(
            f"the adjudication engine does not report the certified root (it reports {door.shown!r})"
        )
    keys = P.load_keys(root)
    rows = {r["row_id"]: r for r in P.load_rows(root, lang)}
    covered, read = pack_plan(root, lang)
    units = [{"unit_id": row_id, "keys": read[row_id]} for row_id in covered if read[row_id]]

    def ask(
        a: Mapping[str, Any], b: Mapping[str, Any], shared: Sequence[Mapping[str, Any]]
    ) -> dict[str, Any] | None:
        user = json.dumps(
            {"property_a": a, "property_b": b, "recorded_on_one_item": list(shared)},
            ensure_ascii=False,
        )
        messages = [{"role": "system", "content": PACK_SYSTEM}, {"role": "user", "content": user}]
        return parse_verdict(planes.judge(messages, PACK_TOKENS))

    def fn(unit: Mapping[str, Any]) -> dict[str, Any]:
        row = rows[unit["unit_id"]]
        a = pack_side(row, S.LANGUAGE_NAMES[lang])
        pairs: dict[str, Any] = {}
        for key_id in unit["keys"]:
            b = pack_side(keys[key_id], S.LANGUAGE_NAMES["en"])
            table = next((s["table"] for s in row["shared"] if s["key_id"] == key_id), [])
            as_filed = [
                {"item": t["entity"], "a": t["row_value"], "b": t["key_value"]} for t in table
            ]
            swapped = [
                {"item": t["entity"], "a": t["key_value"], "b": t["row_value"]} for t in table
            ]
            pairs[key_id] = {
                "replicates": [ask(a, b, as_filed) for _ in range(PACK_REPLICATES)],
                "swap": ask(b, a, swapped),
            }
        return {"pairs": pairs}

    stamp = {"cap": len(covered), "rows_read": len(units), "door": door.shown}
    basis = basis_of(root, "pack", lang)
    return run_leg(
        root,
        "pack",
        lang,
        units,
        fn,
        planes=planes,
        k=k,
        basis=basis,
        restart=restart,
        stamp=stamp,
        allow_fallback_cap=allow_fallback_cap,
    )


# ------------------------------------------------------------------------------------------------ assemble
def assemble(
    root: Path,
    lang: str,
    *,
    with_pack: bool = True,
    wordlist: Mapping[str, frozenset[str]] | None = None,
) -> dict[str, Any]:
    """Join the legs of one language into its signal table and write the table's counts file.

    ``with_pack=False`` builds a table whose pack leg has not run: M3 and M4 then accept nothing and their covered
    set is empty (the counts say so). ``wordlist``: the folded ru-en word list for the report-only signal.
    """
    cfg = P.load_config(root)
    keys = P.load_keys(root)
    rows = P.load_rows(root, lang)
    closes = {leg: leg_whole(root, leg, lang) for leg in ("propose", "d3")}
    closes.update({f"shortlist.{name}": c for name, c in embed_identity(root, lang).items()})
    cands = load_candidates(root, lang)
    proposals = read_leg(root, "propose", lang)
    d3 = read_leg(root, "d3", lang)
    stale = [leg for leg in ("propose", "d3") if closes[leg]["basis"] != basis_of(root, leg, lang)]
    sets = embed_sets(root, lang)
    stale += [
        n
        for n, texts in sets.items()
        if closes[f"shortlist.{n}"]["basis"] != basis_of(root, "shortlist", lang, texts)
    ]
    covered: set[str] = set()
    pack: dict[str, dict] = {}
    if with_pack:
        closes["pack"] = leg_whole(root, "pack", lang)
        if closes["pack"]["basis"] != basis_of(root, "pack", lang):
            stale.append("pack")
        covered = set(pack_plan(root, lang)[0])
        pack = read_leg(root, "pack", lang)
    if stale:
        raise LegRefused(
            f"{lang}: the leg(s) {sorted(stale)} were run on inputs that have since changed (an earlier leg was redone, "
            "or the population, a wording or the cap moved); redo them before the table is assembled"
        )
    row_recs, signals, used = [], [], set()
    for r in rows:
        rid = r["row_id"]
        row_recs.append(
            {
                "row_id": rid,
                "lang": lang,
                "name": r["name"],
                "value_type": r["value_type"],
                "n_facts": r["n_facts"],
                "dimension": r["dimension"],
                "split": S.split_of(cfg.seed, rid),
                "stratum": S.stratum_of(r["n_facts"]),
                "proposal": proposals[rid]["proposal"] if rid in proposals else None,
                "pack_covered": rid in covered,
                "incidence": r["incidence"],
                "examples": r["examples"],
                "entity_types": r["entity_types"],
            }
        )
        shared = {s["key_id"]: s for s in r["shared"]}
        for c in cands.get(rid, []):
            key = keys[c["key_id"]]
            used.add(c["key_id"])
            sh = shared.get(c["key_id"], {"n_comparable": 0, "n_conflict": 0})
            both_text = r["value_type"] == "text" and key["value_type"] == "text"
            reading = d3.get(rid)
            signals.append(
                {
                    "row_id": rid,
                    "key_id": c["key_id"],
                    "routes": c["routes"],
                    "cos_own": c["cos_own"],
                    "cos_prop": c["cos_prop"],
                    "rank_own": c["rank_own"],
                    "rank_prop": c["rank_prop"],
                    "names": reading["names"][c["key_id"]] if reading else None,
                    "context": reading["context"][c["key_id"]] if reading else None,
                    "pack": pack[rid]["pairs"].get(c["key_id"]) if rid in pack else None,
                    "guards": G.row_local(
                        foreign=r["name"],
                        lang=lang,
                        key=key["name"],
                        row_type=r["value_type"],
                        key_type=key["value_type"],
                        row_dim=r["dimension"],
                        key_dim=key["dimension"],
                        n_comparable=sh["n_comparable"],
                        n_conflict=sh["n_conflict"],
                    ),
                    "signals": {
                        "entity_types": G.signal_entity_types(
                            r["entity_types"], key["entity_types"]
                        ),
                        "text_shape": G.signal_text_shape(_values(r, 20), _values(key, 20))
                        if both_text
                        else None,
                        "wordlist": G.signal_wordlist(r["name"], key["name"], wordlist)
                        if wordlist
                        else None,
                        "n_comparable": sh["n_comparable"],
                        "n_conflict": sh["n_conflict"],
                    },
                }
            )
    key_recs = []
    for key_id in sorted(used):
        k = keys[key_id]
        alias = k["aliases"].get(lang, {"n": 0, "incidence": []})
        key_recs.append(
            {
                "key_id": key_id,
                "name": k["name"],
                "value_type": k["value_type"],
                "n_facts": k["n_facts"],
                "dimension": k["dimension"],
                "n_aliases": alias["n"],
                "alias_incidence": alias["incidence"],
                "examples": k["examples"],
                "entity_types": k["entity_types"],
            }
        )
    table = T.build(lang, row_recs, key_recs, signals)
    shas = T.write(root, table)
    stamp = {
        "schema": S.SCHEMA_VERSION,
        "lang": lang,
        "config_sha256": cfg.sha256(),
        "wordlist_sha256": G.WORDLIST_SHA,
        "prompt_sha256": prompt_shas(),
        "files_sha256": shas,
        "rows": len(row_recs),
        "keys": len(key_recs),
        "pairs": len(signals),
        "with_pack": with_pack,
        "rows_without_proposal": sum(r["proposal"] is None for r in row_recs),
        "rows_without_candidates": sum(not cands.get(r["row_id"]) for r in rows),
        "rows_without_d3_reading": sum(
            bool(cands.get(r["row_id"])) and r["row_id"] not in d3 for r in rows
        ),
        "pack_covered_rows": len(covered),
        "pack_rows_read": len(pack),
        "legs": {
            name: {
                "identity_start": c["identity_start"],
                "identity_end": c["identity_end"],
                "width": c["width"],
                "answered": c["answered"],
                "errored": c["errored"],
            }
            for name, c in sorted(closes.items())
        },
    }
    write_counts(root, f"table-{lang}", stamp)
    return stamp
