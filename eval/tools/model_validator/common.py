"""E6 validator — shared primitives every tier imports (Task 1).

What lives here and why:

* **`RunPaths`** — the ONE run-directory contract (design §0.1). Every tier writes under
  ``<root>/<window>/<arm>/<tier>/``; ``arms.json`` sits at the root, shared by both windows.
* **`extract_batch`** — THE production extraction path (`km.claims.extract.extract_chunks`,
  extract.py:1567), called exactly as the live eval adapter calls it
  (adapters_live_claims.py:200-207) with the two PRE-REGISTERED deviations in `DEVIATIONS`.
  No tier may reimplement extraction: repair-once, salvage, overflow bisection, the output
  budget and quote grounding are all in that function, and a probe that skipped them would
  not be measuring what the pipeline does.
* **`build_batch_canon`** — `extract_chunks` grounds EVERY claim of a batch against ONE
  ``canon_text`` (extract.py:1423-1434), so a batch of independent probe items needs one
  synthetic canon with each item's ``char_start``/``char_end`` rewritten to its slice of it.
  Without this, every claim from chunk 2..4 of a 4-chunk batch fails grounding and the probe
  silently measures the harness instead of the model.
* **`GroundingRecorder`** — the raw claims that FAIL grounding are dropped inside
  ``_stage_claim`` and only counted (extract.py:1444-1446); the gfail probe needs the claims
  themselves. `ab_extract_driver.GfailRecorder` cannot be reused: its wrapper is pinned to the
  pre-OI-161 seven-parameter signature and TypeErrors on the ``siblings=``/``reattribution=``
  kwargs extract.py:1806-1818 passes for any batch of ≥2 chunks.
* **`open_raw_log` / `self_load`** — the resumable raw log and the cap-8 self-load pool
  (design §1.3): the sitting is unrepeatable model time, so every unit is appended+flushed and
  a resume retries only what errored.
"""

# OI-487 EXACT-KEY (session 108): anchor_matches binds a label anchor to the model's quote text by substring (eval E11).
# Readings through it rest on the model reproducing anchor text; spot-re-read before citing them again.
# Register: eval/OI487-EXACT-KEY-REGISTER.txt row(s) E11d. OI-487 EXACT-KEY end

from __future__ import annotations

import functools
import hashlib
import json
import logging
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from zh_probe_pack import NO_CACHE, RawLog, run_header

from model_validator import PACK_DIR, REPO_ROOT

__all__ = [
    "CONFIG_SOURCE",
    "DEFAULT_WINDOW",
    "DEVIATIONS",
    "LOAD_NOTE",
    "NAMESPACE_E6",
    "NO_CACHE",
    "TRUST_OCR",
    "TRUST_REAL",
    "TRUST_SCOPE",
    "TRUST_W2",
    "WINDOWS",
    "W1B_INGESTION",
    "W1_INGESTION",
    "W2_RETRIEVAL",
    "GroundingRecorder",
    "RunPaths",
    "anchor_matches",
    "build_batch_canon",
    "default_width",
    "dispatch_snapshot",
    "engine_identity",
    "expected_width",
    "body_expected_width",
    "stamp_width_basis",
    "width_basis",
    "leg_width",
    "extract_batch",
    "homogeneous_weights",
    "item_uuid",
    "load_note",
    "make_chunk",
    "norm_text",
    "open_raw_log",
    "placement",
    "read_jsonl",
    "redact_dsn",
    "self_load",
    "served_extract_engines",
    "sha256_file",
    "unresolved_failures",
    "unresolved_units",
    "utc_now",
    "write_json",
]

# ---------------------------------------------------------------------------- constants

#: The E6 serving WINDOWS, as data (`[B1]`, e6-round-1b-plan §2.6). Every ``--window`` carrier
#: imports this tuple; no module keeps its own literal list, because the w1 pin found nine
#: parsers each carrying a two-element copy and a round-1b window would have had to be added to
#: all of them (and `scorecard --window` carried no `choices` at all, so a typo silently scored
#: against w1's paths).
#:
#: These are STRING LITERALS on purpose: `scripts/e6/env.sh` reads this assignment with
#: `ast.literal_eval` so the bash knob and the Python enum are one list, and a tuple of names
#: would not be literal-evaluable.
WINDOWS = ("w1-ingestion", "w1b-ingestion", "w2-retrieval")
W1_INGESTION, W1B_INGESTION, W2_RETRIEVAL = WINDOWS

#: What ``--window`` defaults to. w1 is the window every runline in the tree already names.
DEFAULT_WINDOW = W1_INGESTION

#: Trust labels — every number this validator prints carries the one that fits its pack
#: (D-IMPL-226 / D-IMPL-228). They are strings, not adjectives: a scorecard row without one is
#: a number whose provenance the reader has to reconstruct.
TRUST_SCOPE = "Fable-silver pack, synthetic-anchored"
TRUST_W2 = "synthetic, Fable-revalidated"
TRUST_REAL = "Fable-silver (machine, real-corpus)"
TRUST_OCR = "Fable-silver (machine, OCR)"

#: Printed next to every cap-8 number so a symmetry PASS is never read as more than it is.
LOAD_NOTE = (
    "PASS at cap-8 self-load per served engine; under-approximates production co-residency "
    "(design §1.3, Fable F9); batch composition fixed across replicates, production rotates it "
    "(PoC leg 4)"
)

#: The two PRE-REGISTERED departures from the production extraction call, recorded in every
#: ``request_shape`` so no reader has to diff this file against the stage handler.
DEVIATIONS = {
    "known_attributes": "[] (cold registry)",
    "reference_plane": "False (production selects by source_type)",
}

#: Namespace for the deterministic item -> chunk_id mapping. `extract_chunks` types
#: ``chunk_id`` as ``uuid.UUID`` (extract.py:1579, :2379), and probe items are identified by a
#: STRING id, so the mapping has to be a pure function of that string — uuid5, never uuid4.
NAMESPACE_E6 = uuid.uuid5(uuid.NAMESPACE_URL, "https://agentkm.local/e6/model-validator")

#: Rows written by these helpers are stamped with this key (G3).
_UTC_KEY = "utc"

LOG = logging.getLogger("model_validator.common")

#: m2: this validator builds its config from ``km.toml`` ONLY (`load_config`), while the
#: production stage handlers run under `effective_config` (cli/main.py:3095), which overlays
#: the admin-editable ``km.config`` rows on top of the toml. Every ``request_shape`` records
#: which of the two it was, so a reader never has to assume, and tier 0 raises a WARN when the
#: DB actually carries an ``extraction.*`` overlay row that this run did not see.
CONFIG_SOURCE = "toml-only"


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- run paths


@dataclass(frozen=True)
class RunPaths:
    """The run-directory contract (design §0.1). ``root`` is the ``…/e6`` directory."""

    root: Path
    window: str
    arm: str

    @property
    def arm_dir(self) -> Path:
        return self.root / self.window / self.arm

    def tier(self, name: str) -> Path:
        """``root/<window>/<arm>/<name>``, created."""
        d = self.arm_dir / name
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def arms_json(self) -> Path:
        """Shared by BOTH windows — the bars/overlay freeze reads across them (G2)."""
        return self.root / "arms.json"


# -------------------------------------------------------------------------- small I/O


def read_jsonl(path: Path | str) -> list[dict]:
    rows: list[dict] = []
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def unresolved_units(rows: list[dict]) -> set[str]:
    """The unit ids that have an error row and NO successful row (M5, was scope_probe m2).

    ``RawLog.errors()`` counts every error row EVER written, so a ``--resume`` that retried a
    unit successfully still reported ``units_failed >= 1`` — and every consumer of that count
    (the CLI's exit code, the scorecard's partial-leg rule) read a healed run as a partial one.
    What "partial" means is a HOLE: a unit the arm never produced a result for. This is that
    set; :func:`unresolved_failures` is its size.

    Lives in ``common`` rather than in one probe because the rule it serves (PREREG §0.5) binds
    every leg — a stale error row must not withhold a verdict from gfail, polarity or the real
    corpus either.
    """
    ok = {str(r["unit_id"]) for r in rows if r.get("unit_id") and not r.get("error")}
    return {str(r.get("unit_id")) for r in rows if r.get("error")} - ok


def unresolved_failures(rows: list[dict]) -> int:
    """``len(unresolved_units(rows))`` — the number of holes, which is what ``units_failed``
    means in every ``scored.json``."""
    return len(unresolved_units(rows))


def write_json(path: Path | str, obj: Any) -> None:
    """Deterministic JSON: ``sort_keys`` so two runs diff cleanly, ``ensure_ascii=False`` so
    RU/ZH surfaces stay readable in the artefact a human reviews."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def norm_text(s: str) -> str:
    """NFKC + casefold + ё→е + whitespace collapse. Shared by `anchor_matches` and the
    scorers so "the same string" means the same thing in both."""
    folded = unicodedata.normalize("NFKC", s or "").casefold().replace("ё", "е")
    return " ".join(folded.split())


def anchor_matches(quote: str, label: dict) -> bool:
    """Does a claim's quote match a label's text anchor? (design §1.2: labels bind to TEXT.)

    Three admissible relations, deliberately asymmetric: the anchor (or its alt) inside the
    quote — the model quoted more context than the anchor names — or the quote inside the
    anchor while carrying ≥60% of it, which is a model that trimmed the anchor rather than one
    that quoted a different fact.
    """
    q = norm_text(quote)
    if not q:
        return False
    anchor = norm_text(str(label.get("quote_anchor") or ""))
    alt = norm_text(str(label.get("anchor_alt") or ""))
    if anchor and anchor in q:
        return True
    if alt and alt in q:
        return True
    if anchor and q in anchor and len(q) >= 0.6 * len(anchor):
        return True
    return False


# ------------------------------------------------------------------------- raw logging


class E6RawLog(RawLog):
    """`zh_probe_pack.RawLog` + a `utc` stamp on every NON-ERROR row (G3).

    Error rows are written by ``RawLog.run`` as ``{unit_id, error}`` and are deliberately left
    unstamped: they are the record that a unit failed, and a resume retries them, so nothing
    reads a timestamp off them.
    """

    def append(self, row: dict[str, Any]) -> None:
        if not row.get("error"):
            row.setdefault(_UTC_KEY, utc_now())
        super().append(row)


def open_raw_log(
    out_dir: Path | str,
    *,
    probe: str,
    endpoints: Sequence[str] = (),
    routes: Sequence[str] = ("/chat/completions",),
    resume: bool = False,
    pack: str | None = None,
    trust_label: str | None = None,
    load_note: str | None = None,
) -> E6RawLog:
    """Open ``<out_dir>/raw.jsonl`` and write the run header as row 0 on a FRESH log.

    ``zh_probe_pack.run_header`` carries no ``kind`` and hard-codes the zh pack path, so both
    are set here: readers select the header by ``kind == "header"``. On resume no second header
    is appended when row 0 already is one.

    m1: ``pack``, ``trust_label`` and ``load_note`` OVERRIDE the defaults for a leg that reads
    a different pack under a different trust label or load posture — the Tier-2 OCR arm
    (``Fable-silver (machine, OCR)``, and width 1 = unloaded), the real-corpus leg
    (``Fable-silver (machine, real-corpus)``) and the stability leg (two sequential pools).
    Without them every raw log claims the scope pack's path and the generic cap-8 note, which
    is a provenance stamp that is simply wrong on three of the legs. Defaults are unchanged,
    so every existing caller keeps its exact header.

    m7: ``RawLog.__init__`` opens the file ``"w"`` when ``resume`` is False, which TRUNCATES an
    existing log. The sitting is unrepeatable model time, so a ``resume=False`` open over a log
    that already carries units is refused rather than obeyed — the operator either meant
    ``--resume`` or meant a new run directory. An empty log, or one carrying only the header
    row, is not a run and is overwritten silently.
    """
    path = Path(out_dir) / "raw.jsonl"
    if not resume and path.exists():
        try:
            existing = read_jsonl(path)
        except (OSError, json.JSONDecodeError):  # a corrupt log is not a run to protect
            existing = []
        if len(existing) > 1:
            raise SystemExit(
                f"{path} already holds {len(existing)} rows: opening it without resume would "
                "TRUNCATE an unrepeatable sitting. Re-run with --resume to continue it, or "
                "point --run-root at a fresh directory."
            )
    log = E6RawLog(Path(out_dir), resume=resume)
    has_header = bool(log.rows) and log.rows[0].get("kind") == "header"
    if not has_header:
        header = dict(run_header(probe, list(endpoints), list(routes)))
        header["kind"] = "header"
        header["pack"] = pack if pack is not None else str(PACK_DIR.relative_to(REPO_ROOT))
        header["load_note"] = load_note if load_note is not None else LOAD_NOTE
        if trust_label is not None:
            header["trust_label"] = trust_label
        log.append(header)
    return log


def self_load(
    units: Iterable[Any],
    work: Callable[[Any], dict],
    *,
    width: int,
    log: RawLog,
    unit_id: Callable[[Any], str],
) -> None:
    """Run ``work`` over ``units`` on a ``width``-wide pool, recording one raw row per unit.

    Width is the cap-8 self-load figure (8 × served extract engines) — ALL replicates go into
    ONE pool so the last replicate never runs at the tail's lower concurrency (design §1.3).

    Semantics are ``RawLog.run``'s (skip units already done, an exception becomes an ``error``
    row rather than the end of the probe), reimplemented here for ONE reason: ``RawLog`` holds
    a single file handle and a plain list, neither of which is safe under a pool. The lock
    covers only the done-check and the append, never the model call.
    """
    lock = threading.Lock()
    done = set(log.done)  # read before the pool starts; nothing else touches the log yet
    pending = [u for u in units if unit_id(u) not in done]
    if not pending:
        return

    def _one(unit: Any) -> None:
        uid = unit_id(unit)
        try:
            row = work(unit)
            if not isinstance(row, dict):
                raise TypeError(f"work() returned {type(row).__name__}, expected dict")
            row = dict(row)
            row["unit_id"] = uid
        except Exception as exc:  # noqa: BLE001 — an error ROW beats a dead sitting
            # m6a: the unit_id stamp lives INSIDE the try. A `work` that returns a non-dict
            # used to raise `TypeError: 'X' object does not support item assignment` OUTSIDE
            # the guard, which escapes `pool.map` and ends the whole sitting.
            # m6b: logged like `RawLog.run` does — an error row nobody sees is a silent
            # degradation.
            LOG.warning("%s FAILED: %s: %s", uid, type(exc).__name__, exc)
            row = {"unit_id": uid, "error": f"{type(exc).__name__}: {exc}"}
        with lock:
            log.append(row)

    with ThreadPoolExecutor(max_workers=max(1, int(width))) as pool:
        list(pool.map(_one, pending))


# ------------------------------------------------------------------- dispatcher health


def dispatch_snapshot(dispatch_url: str | None) -> dict:
    """The dispatcher's ``GET /status`` body, or ``{}`` when it does not answer.

    ``KM_DISPATCH_URL`` is the OpenAI ROUTE base (``…:4100/v1``); ``/status`` lives off the
    control root, which is what ``km status`` itself uses (cli/main.py:878).
    """
    if not dispatch_url:
        return {}
    from km.dispatch.client import control_root
    from km.dispatch.status import fetch_status

    return fetch_status(control_root(dispatch_url)) or {}


def engine_identity(dispatch_url: str | None) -> dict:
    """``snap["engine_identity"]`` — ``{engine: {served, weights, max_model_len} | None}``.

    A DOWN engine is present with a ``None`` value (server.py:245), which is why
    `served_extract_engines` filters on the value and not on the key.
    """
    return dict(dispatch_snapshot(dispatch_url).get("engine_identity") or {})


def placement(dispatch_url: str | None) -> str | None:
    """``snap["placement"]`` (status.py:94) — ``free`` or ``affinity``, or None when dark."""
    snap = dispatch_snapshot(dispatch_url)
    value = snap.get("placement")
    return str(value) if value is not None else None


def _fingerprint(ident: dict) -> tuple:
    """What "the same engine" means: the WEIGHTS at the same window — never the served alias,
    which differs by design on every engine (server.py `_fingerprint`)."""
    return (tuple(ident.get("weights") or ()), ident.get("max_model_len"))


def served_extract_engines(identity: dict, aliases: Sequence[str]) -> list[str]:
    """The aliases that are BOTH configured and answering (identity value not None)."""
    return [a for a in aliases if identity.get(a) is not None]


def homogeneous_weights(identity: dict, aliases: Sequence[str]) -> tuple[bool, str]:
    """Do all served aliases carry the same weights? ``(ok, why)`` — ``why`` NAMES the odd one.

    Zero served aliases is not "trivially homogeneous": it means nothing is serving, which the
    caller must treat as a failure, so it returns False with the aliases named.
    """
    served = served_extract_engines(identity, aliases)
    if not served:
        return False, f"no served engine among {list(aliases)}"
    first = _fingerprint(identity[served[0]])
    for alias in served[1:]:
        fp = _fingerprint(identity[alias])
        if fp != first:
            return (
                False,
                f"{alias} serves {fp} but {served[0]} serves {first}",
            )
    return True, ""


# ------------------------------------------------------------------------------ chunks


def default_width(
    identity: dict,
    aliases: list[str],
    *,
    toml: Mapping[str, Any] | None = None,
    phase: str | None = None,
) -> int:
    """The self-load width: the SUM of the served engines' own DISPATCHER caps.

    ⚠ It read ``8 * served engines`` until OI-434 (2026-09-20). That literal 8 was the
    per-engine cap of BOTH extract engines while the machine served two of them, so the two
    readings agreed — and then the owner re-served extraction as ONE tensor-parallel engine
    spanning both GPUs at ``--max-num-seqs 16`` (``[dispatch.engines] km-extract-1 cap = 16``).
    On that serve the old arithmetic returns 8: half the engine's cap, i.e. a leg that never
    placed the engine under the load its own `LOAD_NOTE` claims. The cap is read from the
    dispatcher's configuration (`extract_engines.pool_width` -> `campaign.cap_of`), which is
    the admission authority, so a future re-serve moves this number with no code change.

    Never 0 — a dark dispatcher still runs — and never below one engine's configured cap.
    """
    served = served_extract_engines(identity, aliases) or list(aliases)[:1]
    expected = expected_width(served, toml=toml, phase=phase)
    return expected if expected is not None else 8 * max(len(served), 1)


def expected_width(
    aliases: Sequence[str],
    *,
    toml: Mapping[str, Any] | None = None,
    phase: str | None = None,
) -> int | None:
    """What FULL self-load is for ``aliases`` on THIS serve — or ``None`` when it cannot be said.

    ``None`` is returned for any set that is not a subset of the CONFIGURED extract engines
    (`extract_engines.configured_extract_aliases`), and that guard is the whole point: a body
    recorded on the two-engine serve is re-read under a km.toml that no longer carries
    ``km-extract-2``, and re-deriving its load basis from today's caps would stamp a frozen
    measurement with a number no leg of it ever ran at. A caller that gets ``None`` keeps the
    pre-registered ``8 x served`` (OI-434).
    """
    from extract_engines import ExtractEnginesUnreadable, configured_extract_aliases, pool_width

    names = [str(a) for a in aliases]
    if not names:
        return None
    try:
        configured = configured_extract_aliases(toml)
    except ExtractEnginesUnreadable:
        return None
    if any(a not in configured for a in names):
        return None
    return pool_width(names, toml, phase=phase)


#: The key a run STAMPS its width basis under, and the companion that says where it came from.
#: Round-1 F3: `expected_width`'s "is this the configured set" guard freezes a TWO-engine body
#: (that set is no longer configured), but it does NOT freeze a future ONE-engine body — the
#: served set would still be the configured one and a re-score would re-read whatever the cap
#: is that day, flipping a width-8 record to NON-EVIDENTIAL against a cap of 16. A run that
#: writes a body therefore records the basis it actually ran at, and every re-score prefers the
#: STAMPED value over a fresh config read. (No body with this shape exists yet: the census over
#: every frozen scope/gfail/polarity body found 15 with two served engines and 8 with none —
#: not one with a single served engine — so nothing already written changes meaning.)
EXPECTED_WIDTH_KEY = "expected_width"
ENGINE_CAPS_KEY = "engine_caps_at_run"


def stamp_width_basis(
    body: dict,
    served: Sequence[str],
    *,
    toml: Mapping[str, Any] | None = None,
    phase: str | None = None,
) -> int | None:
    """Record what FULL self-load was for this run, and return it for `load_note`.

    Writes `EXPECTED_WIDTH_KEY` (the cap sum, or None when the served set is not the configured
    one) and `ENGINE_CAPS_KEY` (the per-engine caps behind it), so a reader of a frozen body can
    see the arithmetic rather than re-derive it from a config that has since moved.
    """
    from extract_engines import engine_caps

    expected = expected_width(served, toml=toml, phase=phase)
    body[EXPECTED_WIDTH_KEY] = expected
    body[ENGINE_CAPS_KEY] = engine_caps(list(served), toml, phase=phase) if served else {}
    return expected


def body_expected_width(body: Mapping[str, Any], served: Sequence[str]) -> int | None:
    """The body's OWN stamped basis when it has one, else ``None`` (the pre-registered basis).

    A body written before `stamp_width_basis` existed carries no key — and every such body is a
    FROZEN record (the census above: 15 with two served engines, 8 with none). Until session 118
    the configured-set guard in `expected_width` returned ``None`` for them because km.toml no
    longer carried ``km-extract-2``; R-118-1 (owner, session 118) RE-SERVED it, so that guard would
    now re-derive a two-engine frozen body's full load from TODAY's caps (16 + 16) — a number no
    leg of it ran at — and flip its width-16 record to NON-EVIDENTIAL. An unstamped body therefore
    keeps the pre-registered ``8 x served`` (``None`` here) whatever the config says today.
    """
    stamped = body.get(EXPECTED_WIDTH_KEY, "absent")
    if stamped == "absent":
        return None
    return int(stamped) if isinstance(stamped, int) and not isinstance(stamped, bool) else None


def leg_width(
    width: int | None,
    identity: dict,
    aliases: list[str],
    *,
    score_only: bool,
    prior_scored: Path | None,
    toml: Mapping[str, Any] | None = None,
    phase: str | None = None,
) -> int:
    """The self-load WIDTH a gfail/polarity body records — an explicit ``--width`` wins; a
    ``--score-only`` re-score keeps the EXISTING ``scored.json``'s ``self_load_width`` (the width the
    leg RAN at); only a run (or a re-score with no prior body) derives :func:`default_width`.

    Lane SERVE / Fable r2 MAJOR-1 (session 118): ``default_width`` reads TODAY's caps, so under
    R-118-1's two-engine km.toml it is 32, and a re-score of a frozen session-69 w1 body (run at
    16) would have rewritten its ``self_load_width`` 16 -> 32 — a load the leg never ran at.
    """
    if width is not None:
        return int(width)
    if score_only and prior_scored is not None and Path(prior_scored).is_file():
        loaded = json.loads(Path(prior_scored).read_text(encoding="utf-8"))
        prior_w = loaded.get("self_load_width") if isinstance(loaded, dict) else None
        if isinstance(prior_w, int) and not isinstance(prior_w, bool) and prior_w > 0:
            return prior_w
    return default_width(identity, aliases, toml=toml, phase=phase)


def width_basis(
    body: dict,
    served: Sequence[str],
    *,
    score_only: bool,
    prior_scored: Path | None,
    toml: Mapping[str, Any] | None = None,
    phase: str | None = None,
) -> int | None:
    """The width basis a body's ``load_note`` is judged against — STAMPED by a run, READ by a re-score.

    Lane SERVE / Fable r1 MAJOR-1 (session 118): a run that EXECUTED stamps today's basis
    (:func:`stamp_width_basis`); a ``--score-only`` re-score never re-derives it from a km.toml
    that has moved since — it carries the EXISTING ``scored.json``'s stamp over into ``body`` and
    reads it through :func:`body_expected_width` (``None`` — the pre-registered ``8 x served`` —
    when that body is unstamped or absent). Before this, gfail/polarity re-scores called
    ``stamp_width_basis`` unconditionally, so under R-118-1's two-engine km.toml a frozen w1 record
    re-scored from "PASS at cap-8 ..." to "NON-EVIDENTIAL load ...".
    """
    if not score_only:
        return stamp_width_basis(body, served, toml=toml, phase=phase)
    prior: dict = {}
    if prior_scored is not None and Path(prior_scored).is_file():
        loaded = json.loads(Path(prior_scored).read_text(encoding="utf-8"))
        prior = loaded if isinstance(loaded, dict) else {}
    for key in (EXPECTED_WIDTH_KEY, ENGINE_CAPS_KEY):
        if key in prior:
            body[key] = prior[key]
    return body_expected_width(prior, served)


def load_note(width: int, served: int, *, expected: int | None = None) -> str:
    """m1: the load caveat has to depend on the load actually applied.

    ``LOAD_NOTE`` says "PASS at cap-8 self-load per served engine". A ``--width 2 --limit 12``
    dry run does not apply that load, and a reader who finds ``LOAD_NOTE`` on such a file
    reads a number that was never taken under the pre-registered condition. Below the cap the
    note says NON-EVIDENTIAL, by name, first.

    ``expected`` (OI-434) is the width the serve's own caps call full — `default_width`.
    Omitted, it stays the pre-registered ``8 x served``, so every frozen window's string is
    byte-for-byte what it always was. When it DIFFERS from that product the cap-8 wording is a
    false sentence about this serve, and the correction rides with it rather than replacing
    it: the pre-registration is what it is, and the reader is told what the engine's cap
    actually was.
    """
    prereg = 8 * max(int(served), 1)
    expected_w = prereg if expected is None else int(expected)
    correction = (
        ""
        if expected_w == prereg
        else (
            f' ⚠ OI-434 (2026-09-20): the pre-registered "cap-8 per served engine" wording is '
            f"THIS window's; the dispatcher's own caps make full self-load {expected_w} over "
            f"{max(int(served), 1)} served extract engine(s) on the serve this leg ran against"
        )
    )
    if int(width) >= expected_w:
        return LOAD_NOTE + correction
    basis = (
        f"8 x {max(int(served), 1)}"
        if expected_w == prereg
        else f"the dispatcher's cap sum over {max(int(served), 1)}"
    )
    return (
        f"NON-EVIDENTIAL load: pool width {int(width)} is BELOW the pre-registered "
        f"{expected_w} (= {basis} served extract engine(s)), so this run did "
        "not place the engine under the load the symmetry number is defined at — read it as a "
        f"dry run, never as a measurement. For the pre-registered condition: {LOAD_NOTE}"
        f"{correction}"
    )


# --------------------------------------------------------------------- arm + overlay


def item_uuid(item_id: str) -> uuid.UUID:
    """The deterministic ``chunk_id`` for a probe item id."""
    return uuid.uuid5(NAMESPACE_E6, item_id)


def make_chunk(
    item_id: str,
    text: str,
    language: str,
    *,
    kind: str = "text",
    char_start: int = 0,
    section: str = "",
    seq: int = 0,
) -> dict:
    """One chunk dict in exactly the shape `extract_chunks` documents (extract.py:1580-1584)
    and the live eval adapter builds (adapters_live_claims.py:200-207).

    ``id`` is a **str** and that is load-bearing: `extract_chunks` keys the model envelope by
    ``c["id"]`` as a string (extract.py:919, :930-932) — production passes ``str(chunk_id)``
    (:2396). A ``uuid.UUID`` here would miss every envelope lookup and silently default-fill
    each chunk to zero claims. ``chunk_id`` stays a real UUID (the payload key).

    ``item_id`` is ours: it maps a returned claim back to the pack row it came from.
    """
    cid = item_uuid(item_id)
    return {
        "id": str(cid),
        "chunk_id": cid,
        "item_id": item_id,
        "language": language,
        "section": section,
        "text": text,
        "char_start": char_start,
        "char_end": char_start + len(text),
        "kind": kind,
        "seq": seq,
        "token_count": None,
    }


def build_batch_canon(chunks: list[dict]) -> str:
    """ONE synthetic canon for a batch of INDEPENDENT probe items; rewrites offsets in place.

    `extract_chunks` grounds every claim against a single ``canon_text``
    (``ground_claim(canon_text, chunk.char_start + local)``, extract.py:1423-1434) and regrounds
    across siblings (:1442). Items batched together therefore have to occupy disjoint slices of
    one string, or only the first item's claims can ground.

    Document-sourced chunks that already carry REAL canonical offsets (the gfail probe) must
    NOT go through this: their caller passes the real document canon and batches chunks of the
    SAME document only.
    """
    parts: list[str] = []
    cursor = 0
    for chunk in chunks:
        text = str(chunk["text"])
        chunk["char_start"] = cursor
        chunk["char_end"] = cursor + len(text)
        parts.append(text)
        cursor += len(text) + 2  # the "\n\n" join
    return "\n\n".join(parts)


# ------------------------------------------------------------------- grounding recorder


class GroundingRecorder:
    """Capture the RAW claims `_stage_claim` drops at the grounding gate (F2).

    `extract_chunks` counts grounding failures and discards the claims (extract.py:1444-1446);
    the gfail probe needs the claim text to classify the failure. `_stage_claim` is resolved as
    a MODULE GLOBAL at call time (``sc = _stage_claim(...)``, extract.py:1812, and
    ``_accepts_sibling_kwargs(_stage_claim)``, :1774), so wrapping the module attribute is the
    supported instrumentation seam.

    Thread safety (G1): installed ONCE per process (never uninstalled per call — the pool
    threads share the module global) and records into a ``threading.local()`` list. The staging
    loop runs on the thread that called `extract_chunks`, so each `extract_batch` drains
    exactly its own rows.

    The wrapper takes ``*args, **kwargs`` and forwards them unchanged, which also keeps
    `_accepts_sibling_kwargs` (:1243) returning True — a wrapper with a pinned signature turns
    the OI-161 sibling retry OFF for the whole run.

    OI-741 (session 136): the wrapper is ``functools.wraps(inner)``-shaped, so ``inspect.signature`` reports the WRAPPED
    function's parameters — it NAMES ``support`` (extract's ``_accepts_support_kwarg``) and ``siblings`` — and a later
    ``support_validator = 'v2'`` staging in the same process no longer refuses ("refusing to run v1 under a v2 label").
    ``uninstall()`` puts back exactly the function ``install()`` wrapped (tests and one-shot tools call it).
    """

    _MARK = "__e6_grounding_recorder__"
    _local = threading.local()
    _lock = threading.Lock()

    @classmethod
    def _rows(cls) -> list[tuple[dict, dict]]:
        rows = getattr(cls._local, "rows", None)
        if rows is None:
            rows = []
            cls._local.rows = rows
        return rows

    @classmethod
    def install(cls) -> None:
        """Idempotent: re-installs only if the module global is not already our wrapper."""
        from km.claims import extract as ex

        with cls._lock:
            inner = ex._stage_claim
            if getattr(inner, cls._MARK, False):
                return

            def wrapper(*args: Any, **kwargs: Any) -> Any:
                counters = kwargs.get("counters")
                before = counters.get("grounding_failures", 0) if isinstance(counters, dict) else 0
                staged = inner(*args, **kwargs)
                if isinstance(counters, dict) and counters.get("grounding_failures", 0) > before:
                    raw_claim = args[0] if args else kwargs.get("raw_claim")
                    chunk = args[1] if len(args) > 1 else kwargs.get("chunk")
                    cls._rows().append((chunk or {}, raw_claim or {}))
                return staged

            # OI-741: expose the wrapped signature (it names `support`).
            functools.update_wrapper(wrapper, inner)
            setattr(wrapper, cls._MARK, True)
            # `setattr`, not `ex._stage_claim = wrapper`: the module attribute is typed as the
            # function's own signature, so a direct assignment is a pyright error that would
            # otherwise need a `# type: ignore`.
            setattr(ex, "_stage_claim", wrapper)  # noqa: B010

    @classmethod
    def uninstall(cls) -> None:
        """OI-741: restore the function ``install()`` wrapped. Idempotent (a no-op when not installed)."""
        from km.claims import extract as ex

        with cls._lock:
            cur = ex._stage_claim
            if getattr(cur, cls._MARK, False):
                setattr(ex, "_stage_claim", getattr(cur, "__wrapped__"))  # noqa: B009, B010

    @classmethod
    def clear(cls) -> None:
        """Drop anything this thread accumulated (called BEFORE each extract_batch)."""
        cls._rows().clear()

    @classmethod
    def drain(cls) -> list[tuple[dict, dict]]:
        """This thread's ``(chunk, raw_claim)`` rows, emptied."""
        rows = cls._rows()
        out = list(rows)
        rows.clear()
        return out


# ------------------------------------------------------------------ the extraction path


def extract_batch(
    llm: Any,
    cfg: Any,
    chunks: list[dict],
    *,
    canon_text: str | None = None,
) -> tuple[list[dict], dict]:
    """Run THE production extraction path over ≤4 chunks and return ``(claims, meta)``.

    Calls `km.claims.extract.extract_chunks` exactly as the live eval adapter does
    (adapters_live_claims.py:200-207) with the pre-registered `DEVIATIONS`. The endpoint the
    batch actually ran on comes from ``on_batch_endpoint`` (extract.py:1578), which fires once
    per TOP-LEVEL batch with ``llm.last_endpoint`` read on the thread that made the call; with
    ``batch_chunks_max = 4`` a ≤4-chunk call is exactly one top-level batch, hence one entry.
    Repair/bisection sub-requests are not attributed — by design.

    ``claims`` are flattened in chunk order, each tagged ``_item_id`` (the pack row it grounded
    to) and ``_chunk_id``. ``meta["grounding_failures"]`` carries the raw claims that were
    dropped at the grounding gate, with the chunk they were attributed to.
    """
    from km.claims import extract as ex
    from km.claims.prompt import EXTRACTOR_VERSION, load_extractor_output_schema

    canon = canon_text if canon_text is not None else build_batch_canon(chunks)
    endpoints: list[dict] = []

    def collect(index: int, endpoint: str) -> None:
        endpoints.append({"batch": int(index), "endpoint": endpoint})

    GroundingRecorder.install()
    GroundingRecorder.clear()
    started = time.perf_counter()
    try:
        payloads, counters = ex.extract_chunks(
            llm,
            cfg,
            chunks,
            known_attributes=[],
            known_concepts=None,
            canon_text=canon,
            on_batch_endpoint=collect,
        )
    finally:
        # Drained in a `finally` so a mid-staging exception cannot leak this unit's rows into
        # the next unit that runs on the same pool thread.
        gfail_rows = GroundingRecorder.drain()
    wall_s = time.perf_counter() - started

    claims: list[dict] = []
    for chunk in chunks:  # chunk order, not dict order — deterministic output
        payload = payloads.get(chunk["chunk_id"]) or {}
        for claim in payload.get("claims", []) or []:
            tagged = dict(claim)
            tagged["_item_id"] = chunk.get("item_id")
            tagged["_chunk_id"] = str(chunk["chunk_id"])
            claims.append(tagged)

    schema_sha = sha256_text(json.dumps(load_extractor_output_schema(), sort_keys=True))
    meta = {
        "endpoints": endpoints,
        "last_usage": getattr(llm, "last_usage", None),
        "n_chunks": len(chunks),
        "wall_s": wall_s,
        "counters": dict(counters or {}),
        "grounding_failures": [
            {
                "item_id": (chunk or {}).get("item_id"),
                "chunk_id": str((chunk or {}).get("chunk_id") or ""),
                "chunk": chunk,
                "raw_claim": raw,
            }
            for chunk, raw in gfail_rows
        ],
        "request_shape": {
            "schema_sha256": schema_sha,
            "prompt_version": EXTRACTOR_VERSION,
            "batch": len(chunks),
            "batch_canon_sha256": sha256_text(canon),
            "deviations": DEVIATIONS,
            "config_source": CONFIG_SOURCE,
        },
    }
    return claims, meta


def redact_dsn(dsn: str) -> str:
    """``postgresql://km:pw@host/db`` -> ``postgresql://km:***@host/db``, userinfo OR query.

    Every tier-2 body that names the database it wrote to is a COMMITTED run artefact, and on
    this host a libpq DSN carries the dev password (OI-398 already counts 22 artefacts that do).
    Lives here, not in a leg: `surge_leg` and `tier2` both write a `db_written_to`, and
    `surge_leg` imports `tier2`, so the shared helper cannot sit in either (lane H3, MINOR-4).
    Rotation and the repo-wide scrub stay W8-3.
    """
    parts = urlsplit(dsn)
    netloc = parts.netloc
    if parts.password is not None:
        netloc = netloc.replace(f":{parts.password}@", ":***@", 1)
    # A libpq URI may carry the credential as a QUERY parameter instead — `?password=…`, the same
    # form `driver.database_name` exists to parse for `?dbname=`. `urlsplit().password` is None
    # there, so the userinfo rewrite alone returned the DSN verbatim (Fable lane-C finding 3).
    query = parts.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        if any(key.lower() == "password" for key, _ in pairs):
            query = urlencode(
                [(key, "***" if key.lower() == "password" else value) for key, value in pairs],
                # `safe="*"` so the mask renders as `password=***` and not as `%2A%2A%2A`: the
                # point of the line is that a human reading the artefact SEES the redaction.
                safe="*",
            )
    if netloc == parts.netloc and query == parts.query:
        return dsn
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))
