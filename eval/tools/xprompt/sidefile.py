"""The xprompt RUN OUTPUTS' side files: shapes, writers, readers, the read tools' door and the offline ``derive``
(TASKPLAN-XB2 r2 section 3.2; session 146 build B2, task XB2-A). Every driver of the test (``xc2.run`` in arm mode for
Leg S, ``xprompt.legr_run`` for Leg R) writes through this module; every read tool reads through it.

FILES of one run, under ``<out>/local-only/<label>/<run id>/`` (LANE.09: text-bearing):

* ``<run id>.xc2-predictions.jsonl`` Leg S only, the harness shape UNCHANGED (``xc2.run`` writes it);
* ``<run id>.calls.jsonl`` one row a call, NO TEXT: xc2.run's fields + ``schema_name``, ``finish_reason``,
  ``stop_reason``, ``prompt_tokens``, ``completion_tokens``, ``max_tokens``, ``guard_sent``, ``cut_screen`` (on a
  length end: production's extraction cut screen, family + run tokens, ``LLMClient._extract_cut_screen``),
  ``latency_ms``, ``response_sha256``; a call that RAISED keeps its row (``ok`` false, ``error`` its class,
  ``raised`` true) and, for the client's empty-content length end (``LLMEmptyAnswer`` after its one retry), the
  ``finish_reason`` and the retry budget the exception names (card section 13 C3: H2 must see it);
* ``<run id>.raw.jsonl`` one row a call, TEXT: ``unit_id``, ``run``, ``call_no``, ``call_unit`` (the ledger unit
  label), ``class``, ``schema_name``, ``system_sha256``, ``request_sha256``, ``chunk_ids``, ``schema_units`` (per chunk
  id the ``u<k>`` entries the request's guided schema asks for; null for a request whose schema has none),
  ``marker_units`` (per chunk id the ``[[u<k>]]`` markers in the request's chunk text: the relation step's unit table
  under the variant, whose schema carries no unit key), ``finish_reason``, ``stop_reason``, ``ok``, ``error``,
  ``response`` (the client's returned text);
* ``<run id>.side.jsonl`` schema ``xp-side/1``, one row a (unit, run): what production STAGED (see :func:`side_row`);
  every stored fact carries its ``unit`` number (the unit whose span its stored offsets name, by production's own
  unit builder: :func:`fact_unit`) so the unit-coverage rules need no text join;
* ``<run id>.derived.jsonl`` schema ``xp-derived/1``, written OFFLINE by ``python -m xprompt.sidefile derive`` from the
  raw answers with production's and B1's own pure functions (see :func:`derive_rows`).

THE READ TOOLS' DOOR (section 3.4; :func:`read_door`): by default a read tool refuses a run whose adapter is not
``live``, a VOID run and a ``--limit-units`` run; ``--not-a-reading`` lets it accept them and stamps its outputs
``of_record`` false. Adapters: ``live`` | ``stub`` | ``synth:<id>`` | ``s0-adapted``.

    # derive a run's drops, unit verdicts and the relation step's pre-union graph (exit 0 ok, 2 refused):
    PYTHONPATH=$PWD/src:$PWD/eval/tools .venv/bin/python -m xprompt.sidefile derive --run-dir D \\
        (--dataset xc2-ds1 | --manifest M | --item-json I) --deployed-toml T
    # (re)write the synthetic golden pair (arm T and arm X of the lane's synthetic document through the stub):
    PYTHONPATH=... .venv/bin/python -m xprompt.sidefile golden --out tests/fixtures/xprompt/side

No model call, no DB, no network (``golden`` runs production's path on a stub client).
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import hashlib
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SIDE_SCHEMA = "xp-side/1"
RAW_SCHEMA = "xp-raw/1"
DERIVED_SCHEMA = "xp-derived/1"
ADAPTERS_FIXED = ("live", "stub", "s0-adapted")
SYNTH_PREFIX = "synth:"
LEGS = ("S", "R")
RUNS_R = ("T1", "T2", "X")
#: the drop kinds of ``derived.drops`` (the translator's dropping dispositions, unit_extract_xp1)
DROP_KINDS = ("claims_subject_dangling", "relations_end_dangling", "relations_self_loop")
#: the ledger unit of a claims-pass request (``extract._unit_tag``): extract:p<phase>:b<batch>:n<chunks>:<kind>
_PHASE = re.compile(r"^extract:p(\d+):")
#: production's chunk-id reader of a unit-indexed request (``unit_extract._CHUNK_ID``) and the chunk block
_CHUNK_BLOCK = re.compile(
    r'<chunk id="([^"]+)" language="[^"]*" section="[^"]*">(.*?)</chunk>', re.S
)
_UNIT_MARK = re.compile(r"\[\[u(\d+)\]\] ")
_EMPTY_FINISH = re.compile(r"finish_reason='([^']*)'")
_EMPTY_BUDGET = re.compile(r"max_tokens=(\d+)")

GOLDEN_DIR = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "xprompt" / "side"
SYNTHETIC_ITEM = (
    Path(__file__).resolve().parents[3]
    / "tests"
    / "unit"
    / "claims"
    / "fixtures"
    / "unit_extract"
    / "synthetic_item.json"
)


class DeriveRefused(Exception):
    """``derive`` cannot make its doors exact (exit 2)."""


def sha_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def canonical(o: Any) -> str:
    return json.dumps(o, sort_keys=True, ensure_ascii=False, default=str)


# ======================================================================================================== file names


def file_names(run_id: str) -> dict[str, str]:
    return {
        "predictions": f"{run_id}.xc2-predictions.jsonl",
        "calls": f"{run_id}.calls.jsonl",
        "raw": f"{run_id}.raw.jsonl",
        "side": f"{run_id}.side.jsonl",
        "derived": f"{run_id}.derived.jsonl",
    }


def write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> str:
    """Write ``rows`` (sorted keys, one per line); returns the file's sha256."""
    data = "".join(canonical(r) + "\n" for r in rows)
    Path(path).write_text(data, encoding="utf-8")
    return sha_text(data)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Every non-blank row of a JSONL file, split on "\n" ONLY (``km.common.jsonl.jsonl_lines``): rows are written
    with ``ensure_ascii=False``, so a U+0085, U+2028 or U+2029 inside a quote or a surface is a byte of a row, never a
    row break (``str.splitlines`` would split there: OI-740, RV-XB2RV2 M1, D-1390)."""
    from km.common.jsonl import jsonl_lines

    out = []
    for n, line in enumerate(jsonl_lines(Path(path).read_text(encoding="utf-8")), 1):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{n}: not JSON ({exc})") from exc
    return out


@dataclass(frozen=True)
class RunFiles:
    """One run directory's record and file paths."""

    run_dir: Path
    run_json: dict[str, Any]

    @property
    def run_id(self) -> str:
        return str(self.run_json["run_id"])

    def path(self, kind: str) -> Path:
        return self.run_dir / file_names(self.run_id)[kind]

    def rows(self, kind: str) -> list[dict[str, Any]]:
        return read_jsonl(self.path(kind))

    @property
    def adapter(self) -> str:
        return str(self.run_json.get("adapter") or "live")

    @property
    def of_record(self) -> bool:
        return bool(self.run_json.get("of_record", self.adapter == "live"))


def load_run(run_dir: Path | str) -> RunFiles:
    d = Path(run_dir)
    rj = d / "run.json"
    if not rj.is_file():
        raise ValueError(f"{d}: no run.json")
    return RunFiles(run_dir=d, run_json=json.loads(rj.read_text(encoding="utf-8")))


def adapter_ok(adapter: str) -> bool:
    return adapter in ADAPTERS_FIXED or (
        adapter.startswith(SYNTH_PREFIX) and len(adapter) > len(SYNTH_PREFIX)
    )


def read_door(run: RunFiles, *, not_a_reading: bool) -> list[str]:
    """Section 3.4's one rule for every read tool: problems (a refusal) unless ``not_a_reading``. A run that is not
    ``live``, a VOID run or a ``--limit-units`` run is NOT A READING; with the flag it is accepted (the caller stamps
    its outputs ``of_record`` false). An unknown adapter refuses even with the flag."""
    rj = run.run_json
    out: list[str] = []
    if not adapter_ok(run.adapter):
        return [f"{run.run_dir}: unknown adapter {run.adapter!r}"]
    if not_a_reading:
        return out
    if run.adapter != "live":
        out.append(
            f"{run.run_dir}: adapter {run.adapter!r} is not a run of record (pass --not-a-reading)"
        )
    if rj.get("void"):
        out.append(f"{run.run_dir}: the run is VOID (NO READING)")
    if rj.get("incomplete"):
        out.append(
            f"{run.run_dir}: the run is INCOMPLETE (the runtime call door cut it): NO READING"
        )
    if rj.get("limit_units") is not None:
        out.append(
            f"{run.run_dir}: a --limit-units run ({rj.get('limit_units')}) is a throwaway, never of record"
        )
    if rj.get("of_record") is False:
        out.append(f"{run.run_dir}: run.json says of_record false")
    return out


def identity_problems(runs: Sequence[RunFiles]) -> list[str]:
    """The S1 runs must share ONE engine identity (PLANE.24): every run's start and end identity of every alias it
    read, compared with production's ``compare_serve_identity`` against the first run's start; an unread one is a
    problem."""
    from km.common.serving import compare_serve_identity

    out: list[str] = []
    if not runs:
        return out
    ref = runs[0].run_json.get("identity_start") or {}
    for r in runs:
        for side in ("identity_start", "identity_end"):
            ids = r.run_json.get(side) or {}
            for alias, base in ref.items():
                cur = ids.get(alias)
                if not base or not cur or not base.get("root") or not cur.get("root"):
                    out.append(f"{r.run_dir.name} {side} {alias}: unread")
                    continue
                changed, unread = compare_serve_identity(base, cur)
                lost = [f for f in unread if base.get(f) is not None]
                if changed or lost:
                    out.append(f"{r.run_dir.name} {side} {alias}: changed {changed} unread {lost}")
    return out


# ======================================================================================================== units


def units_of(chunk: Mapping[str, Any]) -> tuple[tuple[int, int], ...]:
    """The chunk's validator locality units ``[s, e)`` (chunk-local), by production's ONE view path
    (``extract._locality_units`` over a fresh v2 ``_SupportCtx``, as the relation step builds them). ``chunk`` is an
    ``ExtractChunk.as_dict()`` (chunk_id, text, section, language, plurality)."""
    from km.claims import extract as ex

    return ex._locality_units(ex._SupportCtx(mode="v2"), dict(chunk))


def unit_context(chunks: Sequence[Mapping[str, Any]], variant: str | None) -> Any:
    """Production's ``unit_extract.UnitContext`` for ``chunks`` (envelope ids = ``chunk["id"]``)."""
    from km.claims import unit_extract as ue

    return ue.UnitContext(chunks, units_of, variant=variant)


def fact_unit(
    units: Sequence[tuple[int, int]], chunk_char_start: int, char_start: Any, char_end: Any
) -> tuple[int | None, str]:
    """The unit number of a stored fact from its STORED (canonical) offsets: the unit whose span equals the fact's
    chunk-local span (``exact``: the unit-indexed translation sets every fact's span to its unit), else the one unit
    that contains it (``contained``: a grounding tier moved an end inside the unit), else ``(None, 'none')``. Offsets
    only, never a text join (EVAL.12)."""
    if not isinstance(char_start, int) or not isinstance(char_end, int):
        return None, "none"
    s, e = char_start - int(chunk_char_start), char_end - int(chunk_char_start)
    for k, (us, ue_) in enumerate(units):
        if (us, ue_) == (s, e):
            return k, "exact"
    inside = [k for k, (us, ue_) in enumerate(units) if us <= s and e <= ue_]
    if len(inside) == 1:
        return inside[0], "contained"
    return None, "none"


# ======================================================================================================== call capture


def request_shape(
    messages: Sequence[Mapping[str, Any]], extra_body: Mapping[str, Any] | None
) -> dict[str, Any]:
    """What one request asks for, read off its bytes: the guided-schema name, the chunk ids (production's reader), per
    chunk the ``u<k>`` entries of the schema and the ``[[u<k>]]`` markers of its text, the repetition guard sent."""
    from km.claims import unit_extract as ue

    body = extra_body or {}
    rf = body.get("response_format")
    js = rf.get("json_schema") if isinstance(rf, Mapping) else None
    name = js.get("name") if isinstance(js, Mapping) else None
    user = next((str(m.get("content") or "") for m in messages if m.get("role") == "user"), "")
    ids = ue._CHUNK_ID.findall(user)
    schema_units: dict[str, int] | None = None
    schema = js.get("schema") if isinstance(js, Mapping) else None
    chunk_props = (((schema or {}).get("properties") or {}).get("chunks") or {}).get("properties")
    if isinstance(chunk_props, Mapping):
        counts = {
            str(cid): sum(
                1
                for k in ((obj or {}).get("properties") or {})
                if ue._parse_mark(str(k)) is not None
            )
            for cid, obj in chunk_props.items()
        }
        if any(counts.values()):
            schema_units = counts
    marker_units = {cid: len(_UNIT_MARK.findall(text)) for cid, text in _CHUNK_BLOCK.findall(user)}
    guard = body.get("repetition_detection")
    return {
        "schema_name": name,
        "chunk_ids": ids,
        "schema_units": schema_units,
        "marker_units": marker_units,
        "guard_sent": dict(guard) if isinstance(guard, Mapping) else None,
    }


def raised_fields(exc: BaseException) -> dict[str, Any]:
    """What a call that RAISED still tells (card section 13 C3): the client's empty-content length end
    (``LLMEmptyAnswer`` after its one retry) names the finish reason and the retry budget in its message."""
    out: dict[str, Any] = {"raised": True, "finish_reason": None, "retry_max_tokens": None}
    try:
        from km.common.llm import LLMEmptyAnswer
    except ImportError:  # pragma: no cover - km is always importable here
        return out
    if isinstance(exc, LLMEmptyAnswer):
        msg = str(exc)
        m = _EMPTY_FINISH.search(msg)
        b = _EMPTY_BUDGET.search(msg)
        out["finish_reason"] = m.group(1) if m else None
        out["retry_max_tokens"] = int(b.group(1)) if b else None
    return out


def cut_screen(text: Any, finish: Any) -> dict[str, Any] | None:
    """Production's extraction cut screen of a LENGTH-ended answer (an enum family + run tokens; never text)."""
    if finish != "length":
        return None
    from km.common.llm import LLMClient

    family, run_tokens = LLMClient._extract_cut_screen(
        {"message": {"content": text if isinstance(text, str) else ""}}
    )
    return {"family": family, "run_tokens": run_tokens}


#: the call-row keys that are TEXT (never in calls.jsonl) or the raw row's alone
_TEXT_KEYS = ("response",)
_RAW_ONLY = ("chunk_ids", "schema_units", "marker_units")


def number_calls(calls: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The calls of ONE (unit, run) in a deterministic order (unit label, request sha, response sha, error) with
    ``call_no`` 0.. (the fan-out returns them in completion order)."""
    rows = [dict(c) for c in calls]
    rows.sort(
        key=lambda c: (
            str(c.get("unit")),
            str(c.get("request_sha256")),
            str(c.get("response_sha256")),
            str(c.get("error")),
        )
    )
    for n, c in enumerate(rows):
        c["call_no"] = n
    return rows


def split_calls(
    calls: Sequence[Mapping[str, Any]], unit_id: str, run: Any
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(calls.jsonl rows without text, raw.jsonl rows) of ONE (unit, run)'s recorded calls (numbered first)."""
    call_rows, raw_rows = [], []
    for c in number_calls(calls):
        row = {k: v for k, v in c.items() if k not in _TEXT_KEYS and k not in _RAW_ONLY}
        row.update(
            unit_id=unit_id, run=run
        )  # derive joins the calls file to the raw answers on (unit, run, call_no)
        call_rows.append(row)
        raw_rows.append(
            {
                "schema": RAW_SCHEMA,
                "unit_id": unit_id,
                "run": run,
                "call_no": c["call_no"],
                "call_unit": c.get("unit"),
                "class": c.get("class"),
                "schema_name": c.get("schema_name"),
                "system_sha256": c.get("system_sha256"),
                "request_sha256": c.get("request_sha256"),
                "response_sha256": c.get("response_sha256"),
                "chunk_ids": c.get("chunk_ids") or [],
                "schema_units": c.get("schema_units"),
                "marker_units": c.get("marker_units") or {},
                "finish_reason": c.get("finish_reason"),
                "stop_reason": c.get("stop_reason"),
                "ok": c.get("ok"),
                "error": c.get("error"),
                "response": c.get("response"),
            }
        )
    return call_rows, raw_rows


# ======================================================================================================== side rows


def _entity(e: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "surface": e.get("surface"),
        "entity_class": e.get("entity_class"),
        "type_guess": e.get("type_guess"),
        "kind": e.get("kind"),
        "coarse_type": e.get("coarse_type"),
        "passes": sorted(int(x) for x in e["passes"])
        if isinstance(e.get("passes"), list)
        else None,
    }


def _relation(r: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "subj_surface": r.get("subj_surface"),
        "predicate": r.get("predicate"),
        "obj_surface": r.get("obj_surface"),
        "quote": r.get("quote"),
        "unit": r.get("unit"),
        "quote_located_staged": r.get("quote_located"),
    }


def _claim(
    c: Mapping[str, Any], units: Sequence[tuple[int, int]], chunk_char_start: int
) -> dict[str, Any]:
    from xc2.run import harness_claim

    out = harness_claim(c)
    k, how = fact_unit(units, chunk_char_start, c.get("char_start"), c.get("char_end"))
    out.update(
        claim_id=c.get("claim_id"),
        sighting_passes=sorted(int(x) for x in c.get("sighting_passes") or []),
        support=c.get("support"),
        language=c.get("language"),
        unit=k,
        unit_how=how,
    )
    return out


def side_chunk(chunk: Mapping[str, Any], payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """One chunk of a side row: its identity, unit count and what production STAGED for it (``payload`` None = no
    converged payload: lost work)."""
    units = units_of(chunk)
    base = int(chunk.get("char_start") or 0)
    text = str(chunk.get("text") or "")
    rec: dict[str, Any] = {
        "chunk_id": str(chunk.get("chunk_id") or chunk.get("id")),
        "seq": chunk.get("seq"),
        "language": chunk.get("language"),
        "text_sha256": sha_text(text),
        "char_start": base,
        "n_units": len(units),
        "has_payload": payload is not None,
        "entities": [],
        "relations": [],
        "claims": [],
    }
    if payload is not None:
        rec["entities"] = [_entity(e) for e in payload.get("entities") or []]
        rec["relations"] = [_relation(r) for r in payload.get("relations") or []]
        claims = [_claim(c, units, base) for c in payload.get("claims") or []]
        claims.sort(key=lambda c: (c["unit"] is None, c["unit"] or 0, canonical(c)))
        rec["claims"] = claims
        rec["extractor_version"] = payload.get("extractor_version")
    return rec


def _numeric(d: Mapping[str, Any] | None) -> dict[str, Any]:
    return {
        str(k): v
        for k, v in (d or {}).items()
        if isinstance(v, int | float) and not isinstance(v, bool)
    }


def side_row(
    *,
    leg: str,
    arm: str,
    run: Any,
    unit_id: str,
    language: str | None,
    chunks: Sequence[Mapping[str, Any]],
    prep: Any | None,
    adapter: str,
    source_type: str | None = None,
    error: Mapping[str, Any] | None = None,
    cut: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The ``xp-side/1`` row of one (unit, run). ``chunks`` = the document's ``ExtractChunk.as_dict()`` list; ``prep``
    = production's ``ExtractPrep`` (None when the unit raised: ``error`` or ``cut`` says how)."""
    from xc2.run import staging

    if leg not in LEGS:
        raise ValueError(f"leg {leg!r} not in {LEGS}")
    if not adapter_ok(adapter):
        raise ValueError(f"adapter {adapter!r}")
    payloads: dict[str, Any] = {}
    if prep is not None:
        payloads = {str(cid): p for cid, p in prep.payloads.items()}
    ordered = sorted(chunks, key=lambda c: int(c.get("seq") or 0))
    side_chunks = [
        side_chunk(c, payloads.get(str(c.get("chunk_id") or c.get("id")))) for c in ordered
    ]
    counters = _numeric(prep.doc_counters) if prep is not None else {}
    rel = (
        prep.relation_step if prep is not None and isinstance(prep.relation_step, Mapping) else None
    )
    return {
        "schema": SIDE_SCHEMA,
        "leg": leg,
        "arm": arm,
        "run": run,
        "unit_id": unit_id,
        "language": language,
        "source_type": source_type,
        "adapter": adapter,
        "chunks": side_chunks,
        "doc_counters": counters,
        "relation_step": json.loads(canonical(rel)) if rel is not None else None,
        "pass_records": [json.loads(canonical(dataclasses.asdict(r))) for r in prep.pass_records]
        if prep is not None
        else [],
        "n_passes": int(prep.n_passes) if prep is not None else 0,
        "stop_reason": prep.stop_reason if prep is not None else None,
        "staging": staging(counters, sum(len(c["claims"]) for c in side_chunks))
        if prep is not None
        else None,
        "error": dict(error) if error else None,
        "cut": dict(cut) if cut else None,
    }


# ======================================================================================================== derive


def _phase(call_unit: Any) -> int | None:
    m = _PHASE.match(str(call_unit or ""))
    return int(m.group(1)) if m else None


def pooled_phases(pass_records: Sequence[Mapping[str, Any]]) -> set[int]:
    """The claims passes production POOLED into ``doc_counters`` (``extract._aggregate_doc_counters``): the valid
    passes, or every pass when none is valid (its fallback)."""
    valid = {int(r["phase"]) for r in pass_records if not r.get("invalid_pass")}
    return valid or {int(r["phase"]) for r in pass_records}


def _translated(raw: Mapping[str, Any]) -> bool:
    """Whether production ran the translation on this answer: the call returned, and was not cut at the window or by
    the repetition guard (``extract._generate_batch``; ``unit_extract.relation_step``)."""
    return (
        bool(raw.get("ok"))
        and raw.get("finish_reason") != "length"
        and raw.get("stop_reason") != "repetition_detected"
    )


def _relation_drops(
    relations: Any, table: Mapping[str, str], conflicting: set[str]
) -> list[tuple[str, list[Any]]]:
    """(kind, relation key) of every relation B1's resolver drops (``unit_extract_xp1.translate_graph``'s rule, its
    ``_resolve`` called): an end id that does not resolve, or the same id at both ends."""
    from km.claims import unit_extract_xp1 as xp1

    out: list[tuple[str, list[Any]]] = []
    for r in relations if isinstance(relations, list) else []:
        if not isinstance(r, Mapping):
            continue
        subj = xp1._resolve(r.get("subj"), table, conflicting, None)
        obj = xp1._resolve(r.get("obj"), table, conflicting, None)
        key = [r.get("subj"), r.get("predicate"), r.get("obj"), r.get("quote")]
        if subj is None or obj is None:
            out.append(("relations_end_dangling", key))
        elif r.get("subj") == r.get("obj"):
            out.append(("relations_self_loop", key))
    return out


def _add(acc: dict[str, int], more: Mapping[str, Any]) -> None:
    for k, v in more.items():
        if isinstance(v, int) and not isinstance(v, bool):
            acc[k] = acc.get(k, 0) + v


def derive_one(
    side: Mapping[str, Any],
    raws: Sequence[Mapping[str, Any]],
    calls: Sequence[Mapping[str, Any]],
    chunks: Sequence[Mapping[str, Any]],
    variant: str | None,
) -> dict[str, Any]:
    """The ``xp-derived/1`` row of one (unit, run), or :class:`DeriveRefused`. Doors (section 3.2): every call of the
    calls file has its raw answer and no other (call_no and response sha); per call the rebuilt unit counts equal the
    request's ``schema_units`` / ``marker_units``; the translator's event totals over the generations production
    POOLED (claims passes: :func:`pooled_phases`; plus the relation step) equal ``doc_counters``' ``xp1.*`` and
    ``relation_step.xp1``, and the drops counted by kind equal those counters."""
    from km.claims import unit_extract as ue

    uid, run = side["unit_id"], side["run"]
    where = f"{uid} run {run}"
    # door 0: the raw answers are exactly the recorded calls
    want = {(int(c["call_no"]), c.get("response_sha256")) for c in calls}
    have = {(int(r["call_no"]), r.get("response_sha256")) for r in raws}
    if want != have:
        raise DeriveRefused(
            f"{where}: raw answers {len(have)} do not match the calls file's {len(want)}"
        )
    for r in raws:
        resp = r.get("response")
        if r.get("ok") and (
            not isinstance(resp, str) or sha_text(resp) != r.get("response_sha256")
        ):
            raise DeriveRefused(
                f"{where} call {r['call_no']}: the raw answer does not hash to its response_sha256"
            )
    ctx = unit_context(chunks, variant)
    n_units = {str(c["id"]): len(ctx.get(str(c["id"])).units) for c in chunks}
    texts = {str(c["id"]): ctx.get(str(c["id"])).text for c in chunks}
    pooled = pooled_phases(side.get("pass_records") or [])
    xp1: Any = None
    if variant is not None:
        from km.claims import unit_extract_xp1 as xp1

        xp1.check_variant(variant)
    drops: list[dict[str, Any]] = []
    verdicts: list[dict[str, Any]] = []
    pre_union: list[dict[str, Any]] = []
    gens: list[dict[str, Any]] = []
    claims_events: dict[str, int] = {}
    relstep_events: dict[str, int] = {}
    seen_labels: Counter[str] = Counter()
    for r in sorted(raws, key=lambda x: int(x["call_no"])):
        cls = r.get("class")
        if cls not in ("claims", "relation_step"):
            continue
        label = str(r.get("call_unit"))
        gen = f"{label}#{seen_labels[label]}"
        seen_labels[label] += 1
        ids = [str(x) for x in r.get("chunk_ids") or []]
        unknown = [c for c in ids if c not in n_units]
        if unknown:
            raise DeriveRefused(
                f"{where} {gen}: chunk ids {unknown[:3]} are not chunks of the unit"
            )
        # claims calls: the guided schema's u<k> entries; relation-step calls: the [[u<k>]] markers of the chunk text,
        # present only under the variant (today's relation step numbers nothing: no unit table to compare)
        markers = r.get("marker_units") or {}
        asked = (
            r.get("schema_units")
            if cls == "claims"
            else (markers if any(int(v) for v in markers.values()) else None)
        )
        if asked is not None:
            moved = {c: [asked.get(c), n_units[c]] for c in ids if asked.get(c) != n_units[c]}
            if moved:
                raise DeriveRefused(
                    f"{where} {gen}: rebuilt unit counts differ from the request's {moved}"
                )
        phase = _phase(label)
        in_pool = cls == "relation_step" or (phase is not None and phase in pooled)
        g = {"gen": gen, "call_no": r["call_no"], "class": cls, "phase": phase, "pooled": in_pool}
        g["translated"] = _translated(r)
        gens.append(g)
        if not g["translated"]:
            continue
        try:
            got = json.loads(r.get("response") or "")["chunks"]
        except (ValueError, KeyError, TypeError):
            got = None
        if not isinstance(got, Mapping):
            g["parsed"] = False
            if cls == "relation_step":
                continue
        else:
            g["parsed"] = True
        if cls == "claims":
            counters: dict[str, int] = {}
            ue.translate_answer(
                r.get("response"), ids, ctx, counters
            )  # the production translation, events counted
            if in_pool:
                _add(claims_events, counters)
            if not isinstance(got, Mapping):
                continue
            for cid in ids:
                entries = got.get(cid)
                if not isinstance(entries, Mapping):
                    continue
                v = {
                    str(k): (e.get("verdict") if isinstance(e, Mapping) else None)
                    for k, e in entries.items()
                    if ue._parse_mark(str(k)) is not None
                }
                verdicts.append(
                    {"gen": gen, "phase": phase, "pooled": in_pool, "chunk_id": cid, "verdicts": v}
                )
                if xp1 is None:
                    continue
                _ents, _rels, table, conflicting = xp1.translate_graph(
                    entries.get("entities"),
                    entries.get("relations"),
                    texts[cid],
                    n_units[cid],
                    None,
                )
                for kind, key in _relation_drops(entries.get("relations"), table, conflicting):
                    drops.append(
                        {
                            "kind": kind,
                            "chunk_id": cid,
                            "gen": gen,
                            "pooled": in_pool,
                            "relation_key": key,
                        }
                    )
                for key, entry in entries.items():
                    k = ue._parse_mark(str(key))
                    if k is None or k >= n_units[cid] or not isinstance(entry, Mapping):
                        continue
                    for c in entry.get("claims") or []:
                        if not isinstance(c, Mapping):
                            continue
                        if xp1._resolve(c.get("subject"), table, conflicting, None) is None:
                            drops.append(
                                {
                                    "kind": "claims_subject_dangling",
                                    "chunk_id": cid,
                                    "gen": gen,
                                    "pooled": in_pool,
                                    "claim_key": [
                                        k,
                                        c.get("attribute_surface"),
                                        c.get("value_raw"),
                                    ],
                                    "subject_ref": c.get("subject"),
                                }
                            )
        else:  # the relation step: its translated graph per chunk BEFORE union_relation_step
            assert isinstance(got, Mapping)
            counters = {}
            for cid in ids:
                val = got.get(cid)
                val = val if isinstance(val, Mapping) else {}
                if xp1 is not None:
                    ents, rels, n_drop = xp1.stage_relstep_chunk(
                        val, texts[cid], n_units[cid], counters
                    )
                    _ents, _rels, table, conflicting = xp1.translate_graph(
                        val.get("entities"), val.get("relations"), texts[cid], n_units[cid], None
                    )
                    for kind, key in _relation_drops(val.get("relations"), table, conflicting):
                        drops.append(
                            {
                                "kind": kind,
                                "chunk_id": cid,
                                "gen": gen,
                                "pooled": True,
                                "relation_key": key,
                            }
                        )
                else:
                    se = [ue._staged_entity(e) for e in val.get("entities") or []]
                    sr = [ue._staged_relation(x) for x in val.get("relations") or []]
                    n_drop = sum(1 for x in se if x is None) + sum(1 for x in sr if x is None)
                    ents = [x for x in se if x is not None]
                    rels = [x for x in sr if x is not None]
                pre_union.append(
                    {
                        "gen": gen,
                        "chunk_id": cid,
                        "entities": ents,
                        "relations": rels,
                        "malformed_dropped": n_drop,
                    }
                )
            _add(relstep_events, counters)
    doors: dict[str, Any] = {"pooled_phases": sorted(pooled)}
    if xp1 is not None:
        dc = side.get("doc_counters") or {}
        rs = ((side.get("relation_step") or {}).get("xp1")) or {}
        miss_c = {
            k: [claims_events.get(k, 0), int(dc.get(k, 0))]
            for k in xp1.COUNTERS
            if claims_events.get(k, 0) != int(dc.get(k, 0))
        }
        miss_r = {
            k: [relstep_events.get(k, 0), int(rs.get(k, 0))]
            for k in xp1.COUNTERS
            if relstep_events.get(k, 0) != int(rs.get(k, 0))
        }
        if miss_c:
            raise DeriveRefused(
                f"{where}: the pooled claims-pass events differ from doc_counters {miss_c}"
            )
        if miss_r and side.get("relation_step") is not None:
            raise DeriveRefused(
                f"{where}: the relation step's events differ from its record's xp1 block {miss_r}"
            )
        by_kind = Counter(d["kind"] for d in drops if d["pooled"])
        for kind in DROP_KINDS:
            key = xp1.COUNTER_PREFIX + kind
            total = int(dc.get(key, 0)) + int(rs.get(key, 0))
            if by_kind.get(kind, 0) != total:
                raise DeriveRefused(
                    f"{where}: {by_kind.get(kind, 0)} {kind} drops found, the counters say {total}"
                )
        doors.update(claims_events=claims_events, relstep_events=relstep_events, verdict="EQUAL")
    else:
        doors["verdict"] = "EQUAL (arm without a variant: no translator drops)"
    return {
        "schema": DERIVED_SCHEMA,
        "leg": side.get("leg"),
        "arm": side.get("arm"),
        "run": run,
        "unit_id": uid,
        "variant": variant,
        "generations": gens,
        "drops": drops,
        "unit_verdicts": verdicts,
        "relstep_pre_union": pre_union,
        "doors": doors,
    }


def derive_rows(
    run: RunFiles, chunks_of: Callable[[str], Sequence[Mapping[str, Any]]]
) -> list[dict[str, Any]]:
    """The derived rows of one run (every side row with a staged prep), or :class:`DeriveRefused`."""
    variant = run.run_json.get("prompt_variant")
    sides = run.rows("side")
    # the variant is bound to the ARM: an arm X run whose record names no variant would be derived as arm T (no
    # drops, a silent zero for H1), and an arm T run never names one
    arms_seen = {str(s.get("arm")) for s in sides}
    if "X" in arms_seen and variant is None:
        raise DeriveRefused(
            "an arm X run whose run.json names no prompt_variant (contract 3.2: run.json carries it)"
        )
    if arms_seen == {"T"} and variant is not None:
        raise DeriveRefused(f"an arm T run whose run.json names the prompt variant {variant!r}")
    if len(arms_seen) > 1:
        raise DeriveRefused(f"one run file holds side rows of several arms {sorted(arms_seen)}")
    raws = run.rows("raw")
    calls = run.rows("calls")
    by_unit_raw: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in raws:
        by_unit_raw.setdefault((str(r["unit_id"]), str(r["run"])), []).append(r)
    by_unit_call: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for c in calls:
        by_unit_call.setdefault((str(c.get("unit_id")), str(c.get("run"))), []).append(c)
    extra = set(by_unit_raw) - {(str(s["unit_id"]), str(s["run"])) for s in sides}
    if extra:
        raise DeriveRefused(f"raw answers of units with no side row: {sorted(extra)[:3]}")
    out = []
    for s in sides:
        key = (str(s["unit_id"]), str(s["run"]))
        if s.get("error") or s.get("cut"):
            out.append(
                {
                    "schema": DERIVED_SCHEMA,
                    "leg": s.get("leg"),
                    "arm": s.get("arm"),
                    "run": s["run"],
                    "unit_id": s["unit_id"],
                    "variant": variant,
                    "raised": s.get("error") or s.get("cut"),
                    "generations": [],
                    "drops": [],
                    "unit_verdicts": [],
                    "relstep_pre_union": [],
                    "doors": {"verdict": "NOT DERIVED: the unit raised (nothing was pooled)"},
                }
            )
            continue
        out.append(
            derive_one(
                s,
                by_unit_raw.get(key, []),
                by_unit_call.get(key, []),
                chunks_of(str(s["unit_id"])),
                variant,
            )
        )
    return out


# ---------------------------------------------------------------------------------------------------- chunk sources


def chunks_xc2_ds1(dataset_dir: Path | None = None) -> Callable[[str], list[dict[str, Any]]]:
    """XC2-DS-1 passage -> its one-chunk document's chunk dicts, built exactly as the run built them (xc2.run's
    ``passage_item`` through kmeval's ``build_inputs``)."""
    import types

    from xc2 import dataset as ds
    from xc2 import run as xr

    data = ds.load(dataset_dir or ds.DS_DIR)
    by_id = data.by_id()
    build_inputs = xr.kmeval("kmeval.suites.extract.run").build_inputs
    ctx = types.SimpleNamespace(cfg=types.SimpleNamespace(paths={}), llm=None)

    def of(pid: str) -> list[dict[str, Any]]:
        doc, _canon, _sctx, _job = build_inputs(xr.passage_item(by_id[pid]), ctx)
        return [c.as_dict() for c in doc.chunks]

    return of


def chunks_item_json(path: Path) -> Callable[[str], list[dict[str, Any]]]:
    """A ``passrecall.pack.PackItem`` JSON (the lane's synthetic document) -> its chunk dicts (build_inputs' rule)."""
    doc = extract_doc_of_item(path)
    chunks = [c.as_dict() for c in doc.chunks]

    def of(unit_id: str) -> list[dict[str, Any]]:
        if unit_id != str(doc.doc_id):
            raise DeriveRefused(f"unit {unit_id} is not the item's document {doc.doc_id}")
        return chunks

    return of


def chunks_legr(manifest: Path) -> Callable[[str], list[dict[str, Any]]]:
    """Leg R's frozen manifest (XB2-B's ``xprompt.legr_dataset``): the document's chunks as production's reader
    returned them. CONTRACT POINT (XB2-A -> XB2-B): ``legr_dataset.load(manifest)`` returns an object with
    ``extract_doc(doc_id)`` -> ``km.claims.extract.ExtractDoc`` (the same object legr_run hands prepare_extract)."""
    import importlib

    legr = importlib.import_module("xprompt.legr_dataset").load(manifest)
    if not hasattr(legr, "extract_doc"):
        raise DeriveRefused(
            "xprompt.legr_dataset.load(...) has no extract_doc(doc_id) (contract point XB2-A/XB2-B)"
        )

    def of(doc_id: str) -> list[dict[str, Any]]:
        return [c.as_dict() for c in legr.extract_doc(doc_id).chunks]

    return of


def extract_doc_of_item(path: Path) -> Any:
    """``kmeval.suites.extract.run.build_inputs``' ExtractDoc for a PackItem JSON (no ctx is read but its paths)."""
    import types

    from unit_extract_replay import _load_item
    from xc2 import run as xr

    item = _load_item(str(path))
    build_inputs = xr.kmeval("kmeval.suites.extract.run").build_inputs
    ctx = types.SimpleNamespace(cfg=types.SimpleNamespace(paths={}), llm=None)
    doc, _canon, _sctx, _job = build_inputs(item, ctx)
    return doc


def cmd_derive(
    run_dir: Path, chunks_of: Callable[[str], Sequence[Mapping[str, Any]]], deployed_toml: Path
) -> int:
    run = load_run(run_dir)
    out = run.path("derived")
    if out.exists():
        print(
            f"XPSIDE DERIVE REFUSED {out} exists (a derived file is never overwritten)",
            file=sys.stderr,
        )
        return 2
    try:
        rows = derive_rows(run, chunks_of)
    except DeriveRefused as exc:
        print(f"XPSIDE DERIVE REFUSED {exc}", file=sys.stderr)
        return 2
    toml_sha = sha_bytes(Path(deployed_toml).read_bytes())
    for r in rows:
        r["deployed_toml_sha256"] = toml_sha
    sha = write_jsonl(out, rows)
    n_drops = sum(len(r["drops"]) for r in rows)
    print(
        f"XPSIDE DERIVE OK run={run.run_id} units={len(rows)} drops={n_drops} sha256={sha} out={out}"
    )
    return 0


# ======================================================================================================== golden pair


class GoldenStub:
    """The golden pair's stub client: the variant's schemas -> ``xprompt.stub`` (every planted outcome class), today's
    -> ``unit_extract_replay``'s answer, anything else (the support judge) -> ``{}``. Pure functions of the request."""

    def __init__(self) -> None:
        self.last_endpoint: str | None = "km-extract-1"
        self.last_usage: dict[str, Any] | None = None

    def generate_verbose(
        self, messages: list[dict], **kw: Any
    ) -> tuple[str, str | None, str | None]:
        import unit_extract_replay as uer

        from xprompt import stub as xstub

        req = json.loads(
            json.dumps(
                {
                    "messages": messages,
                    "model": kw.get("model"),
                    "max_tokens": kw.get("max_tokens"),
                    "temperature": kw.get("temperature"),
                    "extra_body": kw.get("extra_body"),
                    "read_timeout_s": kw.get("read_timeout_s"),
                    "max_retry_tokens": kw.get("max_retry_tokens"),
                },
                ensure_ascii=False,
            )
        )
        name = str(uer._schema_name(req.get("extra_body")))
        self.last_endpoint = "km-extract-1"
        self.last_usage = {"prompt_tokens": len(str(messages)) // 4, "completion_tokens": 7}
        if name.startswith("km_xp1"):
            return xstub.answer(req, True)
        return uer.answer(req)


def run_document(
    doc: Any,
    canon: str,
    cfg: Any,
    llm: Any,
    variant: str | None,
) -> Any:
    """``prepare_extract`` on ``doc`` with ``llm`` (the variant only when set), the stage's own prepare half."""
    from km.claims.extract import prepare_extract
    from km.orchestrator.core import Job, StageContext

    ctx = StageContext(
        config=cfg,
        llm=llm,
        derived_dir=Path("/nonexistent"),
        raw_dir=Path("/nonexistent"),
        heartbeat=lambda: None,
    )
    job = Job(job_id=0, stage="extract", doc_id=doc.doc_id, payload={}, attempts=1, priority=5)
    kw = {"prompt_variant": variant} if variant is not None else {}
    return prepare_extract(doc, canon, ctx, job, **kw)


def golden(out_dir: Path, item_json: Path = SYNTHETIC_ITEM) -> list[Path]:
    """The synthetic golden pair: arm T and arm X of the lane's synthetic document (7 chunks, en / ru / zh) through
    production's prepare half on :class:`GoldenStub`, recorded by ``xc2.run.RecordingLLM`` (capture on), written as
    two Leg R-shaped run directories (``golden-T1``, ``golden-X``; adapter ``stub``, of_record false) and derived.
    Byte-deterministic under one km.toml."""
    # the env that moves the extraction path (the endpoint, a worker's lane, the phase) is set aside for the run, so a
    # fixture is the same in any shell and under pytest
    saved = {k: os.environ.pop(k) for k in GOLDEN_ENV_SET_ASIDE if k in os.environ}
    try:
        return _golden(out_dir, item_json)
    finally:
        os.environ.update(saved)


#: the process env ``golden`` sets aside (each moves the extraction request or its routing)
GOLDEN_ENV_SET_ASIDE = ("KM_TOML", "KM_EXTRACT_ENDPOINT", "KM_WORKER_INSTANCE", "KM_SYSTEM_PHASE")


def _golden(out_dir: Path, item_json: Path) -> list[Path]:
    from unit_extract_replay import _load_item
    from xc2.run import RecordingLLM

    from km.common.config import load_config
    from xprompt import arms as xarms

    arms = xarms.load()
    item = _load_item(str(item_json))
    doc = extract_doc_of_item(item_json)
    canon = " " * item.canon_base + item.canon_text
    cfg = load_config(
        env_file=Path("/nonexistent/xprompt-golden")
    )  # no env file: nothing of the host is read
    toml = copy.deepcopy(cfg.toml)
    toml["extraction"]["claim_capture"] = (
        False  # the capture sink writes under /srv: off for a fixture
    )
    # ADOPT-XP2A D1 (DEP.03): the fixture states the claims-prompt lever at the base with its paired stamp, never the
    # shipped lever value, so a lever commit never moves the golden pair
    from km.claims.unit_extract import BASE_PROMPT, PROMPT_STAMPS

    tbl = toml["extraction"]["unit_indexed"]
    tbl["prompt_variant"] = BASE_PROMPT
    quant = str(tbl["claim_extractor_version"]).split("/", 1)[0]
    tbl["claim_extractor_version"] = f"{quant}/{PROMPT_STAMPS[BASE_PROMPT]}"
    cfg = dataclasses.replace(cfg, toml=toml, database_url=None)
    chunks = [c.as_dict() for c in doc.chunks]
    made = []
    for arm_name, run in (("T", "T1"), ("X", "X")):
        arm = arms.arm(arm_name)
        llm = RecordingLLM(GoldenStub(), capture=True)
        # ADOPT-XP2A D1: arm T names the base
        prep = run_document(doc, canon, cfg, llm, arm.prompt_variant or BASE_PROMPT)
        run_id = f"golden-{run}"
        d = out_dir / run_id
        d.mkdir(parents=True, exist_ok=False)
        names = file_names(run_id)
        side = side_row(
            leg="R",
            arm=arm_name,
            run=run,
            unit_id=str(doc.doc_id),
            language=item.language,
            source_type=item.source_type,
            chunks=chunks,
            prep=prep,
            adapter="stub",
        )
        call_rows, raw_rows = split_calls(llm.calls, str(doc.doc_id), run)
        for c in call_rows:
            # a fixture is byte-deterministic: the stub's wall-clock latency is zeroed (the only moving field)
            c.update(unit_id=str(doc.doc_id), run=run, latency_s=0.0, latency_ms=0)
        shas = {
            "side": write_jsonl(d / names["side"], [side]),
            "raw": write_jsonl(d / names["raw"], raw_rows),
            "calls": write_jsonl(d / names["calls"], call_rows),
        }
        rj = {
            "schema": "xp-run/1",
            "run_id": run_id,
            "leg": "R",
            "arm": arm_name,
            "run": run,
            "prompt_variant": arm.prompt_variant,
            "arm_file_sha256": arms.sha256,
            "adapter": "stub",
            "of_record": False,
            "void": False,
            "limit_units": None,
            "item": "tests/unit/claims/fixtures/unit_extract/synthetic_item.json",
            "files": {k: names[k] for k in ("side", "raw", "calls", "derived")},
            "sha256": shas,
            "note": "the synthetic golden pair of TASKPLAN-XB2 A0 (xprompt.sidefile golden): NOT A READING",
        }
        (d / "run.json").write_text(
            json.dumps(rj, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        rows = derive_rows(load_run(d), lambda _u: chunks)
        write_jsonl(d / names["derived"], rows)
        made.append(d)
    return made


# ======================================================================================================== CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m xprompt.sidefile")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("derive")
    d.add_argument("--run-dir", required=True, type=Path)
    g = d.add_mutually_exclusive_group(required=True)
    g.add_argument("--dataset", choices=("xc2-ds1",))
    g.add_argument("--manifest", type=Path)
    g.add_argument("--item-json", type=Path)
    d.add_argument("--deployed-toml", required=True, type=Path)
    o = sub.add_parser("golden")
    o.add_argument("--out", type=Path, default=GOLDEN_DIR)
    a = ap.parse_args(argv)
    if a.cmd == "golden":
        for p in golden(a.out):
            print(f"XPSIDE GOLDEN {p}")
        return 0
    # the deployed km.toml is the process config of every production builder derive calls (unit views, folds); set
    # for this command only and restored
    saved = os.environ.get("KM_TOML")
    os.environ["KM_TOML"] = str(Path(a.deployed_toml).resolve())
    try:
        if a.dataset:
            src = chunks_xc2_ds1()
        elif a.manifest:
            try:
                src = chunks_legr(a.manifest)
            except DeriveRefused as exc:
                print(f"XPSIDE DERIVE REFUSED {exc}", file=sys.stderr)
                return 2
        else:
            src = chunks_item_json(a.item_json)
        return cmd_derive(a.run_dir, src, a.deployed_toml)
    finally:
        if saved is None:
            os.environ.pop("KM_TOML", None)
        else:
            os.environ["KM_TOML"] = saved


if __name__ == "__main__":
    sys.exit(main())
