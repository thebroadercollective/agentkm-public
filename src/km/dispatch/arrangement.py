"""The SERVE-ARRANGEMENT record: the owner's stated ``--max-num-seqs`` per engine (owner R-142-98, R-136-89; OI-767).

WHY. "The hardware I use for serving ingest changes from time-to-time and the max concurrency is dependent on the
underlying hardware" (R-142-98): the extract width/cap always follows the owner's STATED serve for the sitting, never a
recorded km.toml value. vLLM does not expose ``max_num_seqs`` today (post-ING-1 design E1: no ``*_info`` label, no
``/server_info`` outside VLLM_SERVER_DEV_MODE), so the owner's statement is the source that works; an engine-reported
value, when a serve exposes one, WINS over the statement (controller decision D-51 A-1) and a disagreement is a
one-line owner notice. vLLM's KV concurrency figure is NEVER a stand-in (R-142-101).

THE CAP PRECEDENCE (one resolver, :func:`resolve_cap`, called by :func:`km.dispatch.config.load_dispatch`):

* SEQ-CAPPED capabilities (:data:`SEQ_CAPPED_CAPABILITIES`): (1) the engine-reported ``max_num_seqs`` (injected by the
  dispatcher only — :func:`load_dispatch` stays pure: no network), (2) the record, (3) km.toml
  ``[dispatch.engines].cap`` / ``[hosts.ceilings]`` — a maintained FALLBACK, never the source.
* MIN-RULED capabilities (:data:`MIN_RULED_CAPABILITIES`: km-decide's R-142-14 "must bind", km-verify's R-138-13):
  cap = min(the ruled km.toml cap, the stated / engine value) when one is stated.
* everything else (the embedders' R-122-24 cap 1 / exemptions, the reranker): km.toml as ruled; the record is ignored.

THE FILE. ``/srv/km/serve/arrangement.json`` (outside every checkout, untracked; ``[dispatch].arrangement_path`` or the
``KM_SERVE_ARRANGEMENT`` environment variable override it — the test suite points the variable at a path that does not
exist). Written ONLY by ``km serve-arrangement set`` (one ``serve.arrangement`` audit row per act, the old file
archived, an atomic replace); schema :data:`SCHEMA`::

    {"schema": "serve-arrangement-v1", "updated_at": "<UTC ISO>",
     "engines": {"<alias>": {"max_num_seqs": N, "stated_at": "<UTC ISO>", "source": "<owner words / ruling id>",
                             "written_by": "...", "reason": "...", "sitting": "<sitting id>" | null,
                             "sitting_kind": "sitting" | "rehearsal" | null,
                             "identity": {"engine", "served_id", "root", "max_model_len"} | null,
                             "identity_unread": "<why the read at set failed>" | null (absent = pre-OI-964),
                             "gpu": ..., "host": ...}}}

The provenance fields are PER ENTRY (the design's schema puts them at the top level): ``set`` is a per-alias act, and
the sitting gate (:func:`sitting_problems`) is per engine.

A MISSING file = km.toml fallback for every engine. A MALFORMED file raises :class:`ArrangementError` (a ValueError, so
every CLI that already turns a dispatcher-config ValueError into a refusal names the path); the dispatcher catches it
and starts on the fallback with an alert (no new single point of failure under Restart=always).

STALENESS (:func:`stated_identity_verdict`; OI-1320, owner R-147-263 / R-147-264): an entry whose identity differs
from the model the owner STATES now (the endpoint -> model record; no engine host is read) is STALE — the cap still
follows the record (the owner's last statement) and the dispatcher raises one alert. (Before OI-1320 the comparison
was against the dispatcher's own ``/v1/models`` read of the engine, :func:`identity_matches`, now unused by it.)
The identity check cannot see a hardware change that keeps url/root/window while the seqs move, so the SITTING STAMP is the gate: a sitting's PRE and S1.1b refuse unless every seq-capped engine's
entry was stated in THIS sitting (:func:`sitting_problems`).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SCHEMA = "serve-arrangement-v1"
SITTING_SCHEMA = "ingest-sitting-v1"
DEFAULT_PATH = Path("/srv/km/serve/arrangement.json")
ENV_PATH = "KM_SERVE_ARRANGEMENT"
#: Capabilities whose cap IS the engine's configured --max-num-seqs (R-136-89).
SEQ_CAPPED_CAPABILITIES = frozenset({"extract", "ocr", "ocr_dots", "generate", "adjudicate"})
#: Owner-ruled caps that must bind (R-142-14 km-decide, R-138-13 km-verify): min(ruled, stated).
MIN_RULED_CAPABILITIES = frozenset({"decide", "verify"})
CAP_SOURCE_ENGINE = "engine"
CAP_SOURCE_ARRANGEMENT = "arrangement"
CAP_SOURCE_TOML = "km.toml"
CAP_SOURCES = (CAP_SOURCE_ENGINE, CAP_SOURCE_ARRANGEMENT, CAP_SOURCE_TOML)
#: A SANITY bound, not a ruled ceiling: no ruling sets it. 4x the largest stated cap so far (16, R-142-98); it catches
#: a typo such as 160. Outside it, ``set`` refuses unless ``--owner-confirmed-out-of-range <ruling id>`` is given.
MAX_NUM_SEQS_SANITY = 64
SITTING_KINDS = ("sitting", "rehearsal")
_RULING_RE = re.compile(r"R-\d+[a-z]?-\d+")


class ArrangementError(ValueError):
    """The record exists but cannot be used (unparsable, wrong schema, a bad entry). The message names the path."""


@dataclass(frozen=True)
class ArrangementEntry:
    alias: str
    max_num_seqs: int
    stated_at: str
    source: str
    written_by: str
    reason: str
    sitting: str | None = None
    sitting_kind: str | None = None
    identity: Mapping[str, Any] | None = None
    gpu: str | None = None
    host: str | None = None
    #: WHY ``identity`` is null (OI-964 / D-298c): the reason the read at ``set`` failed. None on a read identity and on
    #: a record written before the field existed (:func:`identity_status` then says "no reason recorded").
    identity_unread: str | None = None


#: The identity keys a COMPLETE read carries (``set`` stores them; :func:`identity_matches` compares them).
IDENTITY_KEYS = ("engine", "served_id", "root", "max_model_len")
#: OI-1320 (R-147-263 / R-147-264): ``set`` takes the identity from the endpoint -> model record (no engine read); such
#: an identity carries this ``read_source`` and is complete with these keys.
STATED_IDENTITY_SOURCE = (
    "stated: the endpoint -> model record (km.common.modelmap.stated; R-147-264)"
)
STATED_IDENTITY_KEYS = ("served_id", "root")


def identity_status(entry: ArrangementEntry) -> tuple[str, str | None]:
    """``("read", None)`` | ``("unread", why)`` | ``("incomplete", why)`` — an entry's identity, never a silent null.

    OI-964 / D-298c: the 2026-11-17 03:55Z record held ``identity: null`` for three aliases with no reason, and a reader
    of ``identity.max_model_len`` printed a bare None. PURE."""
    return identity_status_of(entry.identity, entry.identity_unread)


def identity_status_of(
    ident: Mapping[str, Any] | None, unread: str | None = None
) -> tuple[str, str | None]:
    """:func:`identity_status` on a bare identity (``set`` checks its fresh read with it). PURE."""
    if ident is None:
        return "unread", unread or (
            "identity null and no reason recorded (written before OI-964 or by hand) — restate with "
            "`km serve-arrangement set` after `km models state` (the identity is the owner's statement, R-147-264)"
        )
    # OI-1320: an identity taken from the owner's STATEMENT has no engine address (none is read) and may state no
    # window; it is complete with its root and served name.
    keys = (
        STATED_IDENTITY_KEYS
        if ident.get("read_source") == STATED_IDENTITY_SOURCE
        else IDENTITY_KEYS
    )
    missing = [k for k in keys if ident.get(k) in (None, "")]
    if missing:
        return (
            "incomplete",
            f"identity read without {', '.join(missing)} (not reported at the read)",
        )
    return "read", None


@dataclass(frozen=True)
class Arrangement:
    path: str
    updated_at: str
    engines: Mapping[str, ArrangementEntry]

    def entry(self, alias: str) -> ArrangementEntry | None:
        return self.engines.get(alias)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_utc(value: Any) -> datetime | None:
    """An ISO-8601 instant as an aware UTC datetime, or None (a naive value is refused: an instant needs a zone)."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo is not None else None


def arrangement_path(
    toml: Mapping[str, Any] | None = None, *, environ: Mapping[str, str] | None = None
) -> Path:
    """``$KM_SERVE_ARRANGEMENT`` > ``[dispatch].arrangement_path`` > :data:`DEFAULT_PATH`."""
    env = os.environ if environ is None else environ
    if env.get(ENV_PATH):
        return Path(env[ENV_PATH])
    d = (toml or {}).get("dispatch") or {}
    p = d.get("arrangement_path") if isinstance(d, Mapping) else None
    if p is not None and (not isinstance(p, str) or not p.strip()):
        raise ArrangementError(f"[dispatch].arrangement_path must be a non-empty string, got {p!r}")
    return Path(p) if p else DEFAULT_PATH


def _entry(alias: str, raw: Any, path: str) -> ArrangementEntry:
    where = f"{path}: engines[{alias!r}]"
    if not isinstance(raw, Mapping):
        raise ArrangementError(f"{where} is not an object")
    n = raw.get("max_num_seqs")
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise ArrangementError(f"{where}.max_num_seqs must be a positive integer, got {n!r}")
    stated = raw.get("stated_at")
    if parse_utc(stated) is None:
        raise ArrangementError(f"{where}.stated_at must be an ISO-8601 UTC instant, got {stated!r}")
    for key in ("source", "written_by", "reason"):
        v = raw.get(key)
        if not isinstance(v, str) or not v.strip():
            raise ArrangementError(f"{where}.{key} must be a non-empty string, got {v!r}")
    sitting = raw.get("sitting")
    if sitting is not None and (not isinstance(sitting, str) or not sitting.strip()):
        raise ArrangementError(
            f"{where}.sitting must be a non-empty string or null, got {sitting!r}"
        )
    kind = raw.get("sitting_kind")
    if kind is not None and kind not in SITTING_KINDS:
        raise ArrangementError(
            f"{where}.sitting_kind must be one of {SITTING_KINDS} or null, got {kind!r}"
        )
    ident = raw.get("identity")
    if ident is not None and not isinstance(ident, Mapping):
        raise ArrangementError(f"{where}.identity must be an object or null")
    unread = raw.get("identity_unread")
    if unread is not None and not isinstance(unread, str):
        raise ArrangementError(f"{where}.identity_unread must be a string or null, got {unread!r}")
    return ArrangementEntry(
        alias=alias,
        max_num_seqs=n,
        stated_at=str(stated),
        source=str(raw["source"]),
        written_by=str(raw["written_by"]),
        reason=str(raw["reason"]),
        sitting=sitting,
        sitting_kind=kind,
        identity=dict(ident) if isinstance(ident, Mapping) else None,
        gpu=raw.get("gpu") if isinstance(raw.get("gpu"), str) else None,
        host=raw.get("host") if isinstance(raw.get("host"), str) else None,
        identity_unread=unread or None,
    )


def parse_arrangement(doc: Any, *, path: str) -> Arrangement:
    """Validate a decoded record. Raises :class:`ArrangementError` naming ``path``."""
    if not isinstance(doc, Mapping):
        raise ArrangementError(f"{path}: the record is not a JSON object")
    if doc.get("schema") != SCHEMA:
        raise ArrangementError(f"{path}: schema {doc.get('schema')!r}, expected {SCHEMA!r}")
    engines = doc.get("engines")
    if not isinstance(engines, Mapping):
        raise ArrangementError(f"{path}: 'engines' must be an object")
    return Arrangement(
        path=path,
        updated_at=str(doc.get("updated_at") or ""),
        engines={str(a): _entry(str(a), raw, path) for a, raw in engines.items()},
    )


def load_arrangement(path: Path | str) -> Arrangement | None:
    """The record at ``path``; None when the file does not exist; :class:`ArrangementError` when it is malformed."""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ArrangementError(f"{p}: unreadable ({type(exc).__name__}: {exc})") from exc
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise ArrangementError(f"{p}: not JSON ({exc})") from exc
    return parse_arrangement(doc, path=str(p))


def resolve_cap(
    capability: str,
    toml_cap: int,
    entry: ArrangementEntry | None,
    engine_seqs: int | None = None,
) -> tuple[int, str, str | None, str | None]:
    """``(cap, cap_source, arrangement_stated_at, note)`` — THE precedence (module docstring). PURE.

    ``note`` is the one-line owner notice when an engine-reported value disagrees with the stated one (D-51 A-1: the
    engine wins)."""
    stated = entry.max_num_seqs if entry is not None else None
    stated_at = entry.stated_at if entry is not None else None
    note = None
    if engine_seqs is not None and stated is not None and engine_seqs != stated:
        note = (
            f"the engine reports max_num_seqs={engine_seqs}, the stated serve says {stated} "
            f"(stated {stated_at}): the engine's value is used (D-51 A-1) — ask the owner to restate"
        )
    if capability in SEQ_CAPPED_CAPABILITIES:
        if engine_seqs is not None:
            return engine_seqs, CAP_SOURCE_ENGINE, stated_at, note
        if stated is not None:
            return stated, CAP_SOURCE_ARRANGEMENT, stated_at, None
        return toml_cap, CAP_SOURCE_TOML, None, None
    if capability in MIN_RULED_CAPABILITIES:
        if engine_seqs is not None and engine_seqs < toml_cap:
            return engine_seqs, CAP_SOURCE_ENGINE, stated_at, note
        if stated is not None and stated < toml_cap:
            return stated, CAP_SOURCE_ARRANGEMENT, stated_at, note
        return toml_cap, CAP_SOURCE_TOML, stated_at if stated is not None else None, note
    return toml_cap, CAP_SOURCE_TOML, None, None


# ---------------------------------------------------------------------------------------------------------------------
# The engine read (pluggable; returns None until a serve exposes a LABELLED max_num_seqs)
# ---------------------------------------------------------------------------------------------------------------------

_INFO_LINE = re.compile(r"^vllm:[A-Za-z0-9_]*_info\{(?P<labels>[^}]*)\}")
_LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


def engine_max_num_seqs(metrics_text: str | None) -> int | None:
    """The engine's own ``max_num_seqs`` from a ``vllm:*_info{...}`` label in its ``/metrics`` text, or None.

    Only a LABEL NAMED ``max_num_seqs`` counts — never a derived figure (the KV concurrency figure is never a
    stand-in, R-142-101). vLLM 0.33/0.34 expose none (design E1), so this returns None on every serve read so far.
    Two different labelled values read as None (ambiguous)."""
    if not metrics_text:
        return None
    found: set[int] = set()
    for line in metrics_text.splitlines():
        m = _INFO_LINE.match(line.strip())
        if not m:
            continue
        for k, v in _LABEL.findall(m.group("labels")):
            if k == "max_num_seqs":
                try:
                    n = int(v)
                except ValueError:
                    continue
                if n > 0:
                    found.add(n)
    return found.pop() if len(found) == 1 else None


# ---------------------------------------------------------------------------------------------------------------------
# Staleness
# ---------------------------------------------------------------------------------------------------------------------


def _hostport(url: Any) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    s = url.strip()
    x = urlsplit(s if "://" in s else f"http://{s}")
    h = (x.hostname or "").lower()
    if h.endswith(".local"):
        h = h[: -len(".local")]
    try:
        port = x.port
    except ValueError:
        return None
    return f"{h}:{port}" if h and port else (h or None)


def identity_matches(
    recorded: Mapping[str, Any] | None, probed: Mapping[str, Any] | None, engine_url: str | None
) -> bool | None:
    """True / False / None (= UNREAD) — does the record's identity still describe the engine the dispatcher reads?

    ``recorded`` = the entry's identity read at ``set`` time (``engine`` = the route's api_base, ``root``,
    ``max_model_len``); ``probed`` = the dispatcher's own ``/v1/models`` read (``weights`` list, ``max_model_len``);
    ``engine_url`` = the dispatcher's ``[hosts.urls]`` address for the alias. Unread on any side -> None."""
    if not isinstance(recorded, Mapping) or not isinstance(probed, Mapping):
        return None
    root = recorded.get("root")
    weights = list(probed.get("weights") or [])
    if not root or not weights:
        return None
    if weights != [root]:
        return False
    if recorded.get("max_model_len") != probed.get("max_model_len"):
        return False
    rec_hp, url_hp = _hostport(recorded.get("engine")), _hostport(engine_url)
    if rec_hp is None or url_hp is None:
        return None
    return rec_hp == url_hp


def identity_matches_stated(
    recorded: Mapping[str, Any] | None, stated: Mapping[str, Any] | None
) -> bool | None:
    """True / False / None (= UNREAD) — does the cap entry's identity still describe the model the owner STATES now?

    OI-1320 (owner R-147-263 / R-147-264): the dispatcher reads no engine host, so ``cap_stale`` compares two records:
    ``recorded`` = the entry's identity taken at ``set`` (``root``, ``max_model_len``) and ``stated`` = the endpoint ->
    model record's entry as the dispatcher shapes it (``weights`` list, ``max_model_len``). A different root is stale;
    a window is compared only when both sides carry one (a statement need not state it). Unread on either side -> None.
    The engine host:port is never compared (there is none to read). PURE."""
    if not isinstance(recorded, Mapping) or not isinstance(stated, Mapping):
        return None
    root = recorded.get("root")
    weights = list(stated.get("weights") or [])
    if not root or not weights:
        return None
    if weights != [root]:
        return False
    a, b = recorded.get("max_model_len"), stated.get("max_model_len")
    if a is not None and b is not None and a != b:
        return False
    return True


#: The cap identity's VERDICT against the owner's statement (:func:`stated_identity_verdict`; lane s147-hostreads2,
#: owner R-147-263 / R-147-264). ``stated`` is clean; the other three need the owner (``stale``: restate the cap;
#: ``not_stated``: state the model; ``restate``: the cap carries no model and the model was stated after it).
VERDICT_STATED = "stated"
VERDICT_NOT_STATED = "not_stated"
VERDICT_STALE = "stale"
VERDICT_RESTATE = "restate"
#: A record entry for an alias that is not an endpoint of either phase in km.toml (a leftover: no cap is applied and
#: ``km models state`` refuses it) — ``km serve-arrangement show`` only; the dispatcher never judges such an entry.
VERDICT_NOT_AN_ENDPOINT = "not_an_endpoint"
#: The verdicts that mean "the staleness check has no statement to compare" (the OI-975 class and alert key on them).
VERDICTS_UNBASED = (VERDICT_NOT_STATED, VERDICT_RESTATE)


def stated_identity_verdict(
    alias: str, entry: ArrangementEntry, stated: Mapping[str, Any] | None
) -> tuple[str, str | None]:
    """``(verdict, note)`` — does the cap entry describe the model the owner STATES now? RECORDS ONLY, PURE.

    OI-1320 follow-up (lane s147-hostreads2; owner R-147-263 / R-147-264): the cap's identity is judged against the
    endpoint -> model record (``stated``: the dispatcher's shape, ``{"weights": [root], "max_model_len", "at"}``, or
    None when nothing is stated), never against an engine host, and NEVER renders a stored ``identity_unread`` text
    or a legacy ``engine`` address (both were written by the retired engine read at ``set``):

    * nothing stated -> ``not_stated`` (attention: ``km models state``);
    * the entry records a root (a stated identity, or a legacy engine-read one) -> its root against the statement
      (:func:`identity_matches_stated`): equal -> ``stated``; different -> ``stale``;
    * the entry records no root (identity null, written while the engine read failed) -> the TIMES decide: the model
      stated at or before the cap was stated means the cap was stated for that model -> ``stated``; a model stated
      AFTER the cap (or a time that does not parse) -> ``restate`` (the cap may describe an older serve)."""
    weights = list((stated or {}).get("weights") or []) if isinstance(stated, Mapping) else []
    if not weights:
        return VERDICT_NOT_STATED, (
            f"not stated: no model is stated for {alias} — `km models state --alias {alias} --model <root> "
            "--source ...` (R-147-264), then restate the cap"
        )
    ident = entry.identity if isinstance(entry.identity, Mapping) else None
    root = ident.get("root") if ident is not None else None
    if root:
        match = identity_matches_stated(ident, stated)
        if match:
            return VERDICT_STATED, None
        return VERDICT_STALE, (
            f"the cap was stated for {root}; the model stated now is {weights[0]} — restate the cap "
            "(`km serve-arrangement set`)"
        )
    assert isinstance(stated, Mapping)  # weights were read off it
    model_at, cap_at = parse_utc(stated.get("at")), parse_utc(entry.stated_at)
    if model_at is not None and cap_at is not None and model_at <= cap_at:
        return VERDICT_STATED, None
    return VERDICT_RESTATE, (
        f"the cap (stated {entry.stated_at}) records no model and {weights[0]} was stated after it "
        f"({stated.get('at')}) — restate the cap (`km serve-arrangement set`, R-147-264)"
    )


def stated_cap_identity(alias: str, config: Any) -> dict[str, Any] | None:
    """The model the owner STATES for ``alias`` in the shape :func:`stated_identity_verdict` and the dispatcher's
    cross-engine check compare: ``{"served": [name], "weights": [root], "max_model_len", "at", "source": "stated"}``,
    or None when nothing is stated (``km.common.modelmap.stated``: the record's entry, basis stated only). NO engine
    host and no gateway is read; never raises. ``config`` is a Config or a bare km.toml mapping."""
    try:
        from km.common import modelmap

        b = modelmap.stated(alias, config=config)
    except Exception:  # noqa: BLE001 — stated() never raises; an unreadable statement is "no statement"
        return None
    if not b.model:
        return None
    return {
        "served": [str(b.served_name or alias)],
        "weights": [str(b.model)],
        "max_model_len": b.max_model_len,
        "at": b.at,
        "source": "stated",
    }


def verdict_match(verdict: str) -> bool | None:
    """The :func:`cap_stale_value` ``match`` of a verdict: stated -> True, stale -> False, otherwise None (unread)."""
    return True if verdict == VERDICT_STATED else (False if verdict == VERDICT_STALE else None)


def cap_stale_value(cap_source: str, match: bool | None) -> str:
    """The THREE-valued ``cap_stale`` rendered on /status: ``"true"`` | ``"false"`` | ``"unread"``.

    Arrangement-sourced: the identity verdict (unread is never false). Engine-sourced: ``"false"`` (the engine is the
    configuration). km.toml fallback: ``"unread"`` — there is no statement to certify, and a sitting refuses on it."""
    if cap_source == CAP_SOURCE_ENGINE:
        return "false"
    if cap_source == CAP_SOURCE_ARRANGEMENT:
        return "unread" if match is None else ("false" if match else "true")
    return "unread"


# ---------------------------------------------------------------------------------------------------------------------
# Writing (``km serve-arrangement set`` only)
# ---------------------------------------------------------------------------------------------------------------------


def validate_max_num_seqs(n: int, *, owner_ruling: str | None = None) -> None:
    """1..:data:`MAX_NUM_SEQS_SANITY`; outside it REFUSED unless ``owner_ruling`` names a ruling id."""
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise ArrangementError(f"--max-num-seqs must be a positive integer, got {n!r}")
    if n > MAX_NUM_SEQS_SANITY:
        if owner_ruling is None or not _RULING_RE.fullmatch(owner_ruling.strip()):
            raise ArrangementError(
                f"--max-num-seqs {n} is above the sanity bound {MAX_NUM_SEQS_SANITY} (a typo guard, not a ruled "
                "ceiling): pass --owner-confirmed-out-of-range <ruling id> if the owner stated it"
            )


def entry_dict(
    *,
    max_num_seqs: int,
    source: str,
    written_by: str,
    reason: str,
    stated_at: str | None = None,
    sitting: Mapping[str, Any] | None = None,
    identity: Mapping[str, Any] | None = None,
    gpu: str | None = None,
    host: str | None = None,
    identity_unread: str | None = None,
) -> dict[str, Any]:
    """One entry. ``identity_unread`` = why the identity read failed; it is kept only when ``identity`` is null (a
    read identity carries no reason), and a null identity with no reason stays legal (:func:`identity_status`)."""
    return {
        "max_num_seqs": int(max_num_seqs),
        "stated_at": stated_at or utc_now(),
        "source": source,
        "written_by": written_by,
        "reason": reason,
        "sitting": (sitting or {}).get("sitting_id") if sitting else None,
        "sitting_kind": (sitting or {}).get("kind") if sitting else None,
        "identity": dict(identity) if identity else None,
        "identity_unread": (identity_unread or None) if not identity else None,
        "gpu": gpu,
        "host": host,
    }


def updated_doc(
    old: Arrangement | None, entries: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """The new record: the old entries kept, ``entries`` replacing theirs. Validated before it is returned."""
    engines: dict[str, Any] = {}
    if old is not None:
        for a, e in old.engines.items():
            engines[a] = {
                "max_num_seqs": e.max_num_seqs,
                "stated_at": e.stated_at,
                "source": e.source,
                "written_by": e.written_by,
                "reason": e.reason,
                "sitting": e.sitting,
                "sitting_kind": e.sitting_kind,
                "identity": dict(e.identity) if e.identity else None,
                "identity_unread": e.identity_unread,
                "gpu": e.gpu,
                "host": e.host,
            }
    engines.update({a: dict(v) for a, v in entries.items()})
    doc = {"schema": SCHEMA, "updated_at": utc_now(), "engines": engines}
    parse_arrangement(doc, path="<candidate>")
    return doc


def write_arrangement(path: Path | str, doc: Mapping[str, Any]) -> Path | None:
    """Archive the current file (``<dir>/archive/arrangement.<UTC>.json``) and atomically replace it with ``doc``.

    Returns the archive path (None when there was no file). Validates ``doc`` first; nothing is written on a refusal.
    """
    p = Path(path)
    parse_arrangement(doc, path=str(p))
    p.parent.mkdir(parents=True, exist_ok=True)
    archived: Path | None = None
    if p.exists():
        arch = p.parent / "archive"
        arch.mkdir(exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        archived = arch / f"{p.stem}.{stamp}{p.suffix}"
        archived.write_bytes(p.read_bytes())
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(
        json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    os.replace(tmp, p)
    back = json.loads(p.read_text(encoding="utf-8"))
    if back != json.loads(json.dumps(doc)):
        raise ArrangementError(f"{p}: the written record does not read back equal")
    return archived


def unequal_extract_notice(caps: Mapping[str, int]) -> str | None:
    """``extract caps unequal: a=n, b=m (width = sum)`` — allowed (the scheduler admits per engine), but said."""
    if len(set(caps.values())) <= 1:
        return None
    parts = ", ".join(f"{a}={n}" for a, n in sorted(caps.items()))
    return f"extract caps unequal: {parts} (width = sum = {sum(caps.values())})"


# ---------------------------------------------------------------------------------------------------------------------
# The sitting stamp (SITTING.json) and the gates that read it
# ---------------------------------------------------------------------------------------------------------------------


def new_sitting(kind: str = "sitting", *, now: str | None = None) -> dict[str, Any]:
    if kind not in SITTING_KINDS:
        raise ArrangementError(f"sitting kind must be one of {SITTING_KINDS}, got {kind!r}")
    opened = now or utc_now()
    return {
        "schema": SITTING_SCHEMA,
        "sitting_id": f"{kind}-{opened.replace(':', '').replace('-', '')}-{uuid.uuid4().hex[:8]}",
        "opened_at": opened,
        "kind": kind,
    }


def read_sitting(path: Path | str) -> dict[str, Any]:
    p = Path(path)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ArrangementError(
            f"{p}: the sitting file is unreadable ({type(exc).__name__}: {exc})"
        ) from exc
    if (
        not isinstance(doc, Mapping)
        or doc.get("schema") != SITTING_SCHEMA
        or not isinstance(doc.get("sitting_id"), str)
        or parse_utc(doc.get("opened_at")) is None
        or doc.get("kind") not in SITTING_KINDS
    ):
        raise ArrangementError(f"{p}: not a {SITTING_SCHEMA} file (sitting_id, opened_at, kind)")
    return dict(doc)


def sitting_problems(
    arr: Arrangement | None, aliases: Iterable[str], sitting: Mapping[str, Any]
) -> list[str]:
    """Why the stated serve does NOT cover this sitting — one line per alias; ``[]`` = every alias was stated in it.

    An entry counts only when its ``sitting`` equals this sitting's id, its ``sitting_kind`` equals the sitting's kind
    (a rehearsal's statement never serves the real sitting) and its ``stated_at`` is at or after ``opened_at``."""
    out: list[str] = []
    opened = parse_utc(sitting.get("opened_at"))
    for alias in sorted(set(aliases)):
        e = arr.entry(alias) if arr is not None else None
        if e is None:
            out.append(
                f"{alias}: no stated max_num_seqs in the serve-arrangement record — ask the owner (one line)"
            )
            continue
        if e.sitting != sitting.get("sitting_id") or e.sitting_kind != sitting.get("kind"):
            out.append(
                f"{alias}: stated for sitting {e.sitting!r} ({e.sitting_kind}), not this {sitting.get('kind')} "
                f"{sitting.get('sitting_id')!r} — restate the serve"
            )
            continue
        st = parse_utc(e.stated_at)
        if opened is None or st is None or st < opened:
            out.append(
                f"{alias}: stated_at {e.stated_at} is before the sitting opened ({sitting.get('opened_at')})"
            )
    return out


_SWITCHED = re.compile(r"#\s*SWITCHED\s+(\d{4}-\d{2}-\d{2})")


def last_phase_switch_date(toml_text: str) -> date | None:
    """The newest ``# SWITCHED <UTC date>`` stanza on the ``[system]`` ``phase =`` line — the switch ledger
    ``scripts/ops/kmtoml_lever.py set-phase`` writes. None when there is none."""
    in_system = False
    for raw in toml_text.splitlines():
        line = raw.strip()
        if line.startswith("["):
            in_system = line.split("#", 1)[0].strip() == "[system]"
            continue
        if in_system and re.match(r"phase\s*=", line):
            dates = [date.fromisoformat(d) for d in _SWITCHED.findall(line)]
            return max(dates) if dates else None
    return None


def unrestated(arr: Arrangement | None, aliases: Iterable[str], since: date | None) -> list[str]:
    """The seq-capped aliases with no entry, or an entry stated BEFORE the UTC day ``since`` (the previous switch).

    Granularity is the switch ledger's: a UTC DATE. A statement on the same UTC day as the switch counts as restated —
    the strict check is the sitting stamp (:func:`sitting_problems`) at S1.1b / the acceptance PRE."""
    out = []
    for alias in sorted(set(aliases)):
        e = arr.entry(alias) if arr is not None else None
        if e is None:
            out.append(alias)
            continue
        st = parse_utc(e.stated_at)
        if since is not None and (st is None or st.date() < since):
            out.append(alias)
    return out
