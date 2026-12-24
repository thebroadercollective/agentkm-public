"""The fanned-out scorer, the serve door, and the canary reading (PLAN rows T1.5 / T3).

**Scoring writes nothing to any store.** ``score`` reads packs (built on the calling thread, before
the fan-out), sends batches through ``km.common.bounded_run`` at the engine's dispatcher cap (OI-390:
every call still self-admits at ``km-dispatch /acquire`` through ``km.common.llm``) and appends ONE
decision record per tension to a JSONL decision log. The log is the resume cursor (a batch with a
non-error row is decided) and the frozen artefact the certification draw, the scorer and ``apply``
read. Every call is cache-busted (OI-57) and states ``enable_thinking`` explicitly (OI-407).

**The serve door** asks the entity-merge plane's question with its bytes
(``km.claims.adjudication.campaign.read_serve_roots`` + ``classify_serve_roots``): an unreadable or
ambiguous engine root REFUSES with no bypass; a KNOWN different root refuses unless the caller
permits it (a named rehearsal) — and the reading is recorded on every decision record.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from km.claims.adjudication.campaign import NO_CACHE  # N-1: imported, never copied
from km.claims.tension_adjudication import packs as P
from km.claims.tension_adjudication import verdicts as V
from km.claims.tension_adjudication.config import TensionConfig, prompt_body
from km.common.jsonl import jsonl_lines
from km.common.llm import thinking_kwargs


class ServeRefused(RuntimeError):
    pass


def screen_serve(cfg: TensionConfig, *, permitted: bool = False, get: Any = None) -> dict[str, str]:
    """``{endpoint: stated root}`` (R-147-264; campaign.read_serve_roots) or raise :class:`ServeRefused`.

    Exactly ONE resolved endpoint is required (one engine, one root on the record). ``door_root`` is
    the shared ``[adjudication].certified_root``; the certificate's OWN root is checked again at
    apply (``certified.assert_apply_permitted``).
    """
    from km.claims.adjudication.campaign import classify_serve_roots, read_serve_roots

    if len(cfg.endpoints) != 1:
        raise ServeRefused(
            f"the tension plane needs exactly ONE resolved endpoint (phase {cfg.phase!r} resolved "
            f"{list(cfg.endpoints)})"
        )
    if not cfg.door_root:
        raise ServeRefused("no [adjudication].certified_root — the door has nothing to compare")
    roots = read_serve_roots(cfg.endpoints, get=get)
    mismatched, unreadable, shown = classify_serve_roots(cfg.endpoints, roots, cfg.door_root)
    if unreadable:
        raise ServeRefused(
            f"refusing: no weights root is stated for the endpoint ({shown}). No bypass — "
            "'nobody said' is not evidence about any weights."
        )
    if mismatched and not permitted:
        raise ServeRefused(
            f"refusing: engine root is not the certified adjudication weights ({shown}; door root "
            f"{cfg.door_root}). A named REHEARSAL may permit it explicitly; nothing certified can."
        )
    return dict(roots)


@dataclass(frozen=True)
class Batch:
    unit_id: str
    packs: tuple[P.TensionPack, ...]


def batches(packs: Sequence[P.TensionPack], size: int) -> list[Batch]:
    return [
        Batch(unit_id=f"b{i // size:06d}", packs=tuple(packs[i : i + size]))
        for i in range(0, len(packs), size)
    ]


def score_batch(
    llm, batch: Batch, *, cfg: TensionConfig, model: str, system_prompt: str
) -> list[dict[str, Any]]:
    """All replicates for one batch → one reconciled record per tension (no store write)."""
    messages = P.build_messages(
        list(batch.packs), system_prompt=system_prompt, fields=cfg.model_pole_fields()
    )
    per: dict[str, list[V.ReplicateRow | None]] = {p.tension_id: [] for p in batch.packs}
    for _ in range(cfg.replicates):
        raw = llm.generate(
            messages,
            model=model,
            max_tokens=cfg.max_tokens,
            temperature=0.0,
            extra_body={**NO_CACHE, **thinking_kwargs(False)},
        )
        parsed = V.parse_reply(raw)
        for tid in per:
            per[tid].append(parsed.get(tid))
    out = []
    for p in batch.packs:
        reps = per[p.tension_id]
        verdicts = [r.verdict if r else None for r in reps]
        out.append(
            {
                "unit_id": batch.unit_id,
                "tension_id": p.tension_id,
                "ttype": p.ttype,
                "pair_script": P.pair_script(p),
                "same_document": p.same_document,
                "pole_hash": p.pole_hash,
                "verdicts": verdicts,
                "reasons": [r.reason if r else "" for r in reps],
                "action": V.reconcile(verdicts, replicates=cfg.replicates),
            }
        )
    return out


def read_log(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in jsonl_lines(path.read_text(encoding="utf-8")) if line]


def decision_records(path: Path) -> list[dict[str, Any]]:
    """The decision records (error rows dropped; the LAST record per tension wins on a resume)."""
    out: dict[str, dict[str, Any]] = {}
    for row in read_log(path):
        if "tension_id" in row and "error" not in row:
            out[row["tension_id"]] = row
    return list(out.values())


def score(  # noqa: PLR0913 - one driver; every argument is a recorded term of the run
    llm,
    packs: Sequence[P.TensionPack],
    *,
    cfg: TensionConfig,
    log_path: Path,
    width: int,
    stamp: Mapping[str, Any],
    log: Callable[[str], None] = print,
    should_halt: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Score ``packs`` at width ``width`` into ``log_path`` (resumable). Writes no store.

    ``stamp`` (config_sha, producer_sha, endpoint, serve_roots, campaign_id …) is merged into every
    record so the log is self-describing.
    """
    from km.common.bounded_run import bounded_run

    system_prompt = prompt_body(cfg.prompt_file)
    model = cfg.endpoints[0]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    decided = {r["unit_id"] for r in read_log(log_path) if "error" not in r}

    def fn(b: Batch) -> dict[str, Any]:
        return {
            "unit_id": b.unit_id,
            "records": score_batch(llm, b, cfg=cfg, model=model, system_prompt=system_prompt),
        }

    def append(row: dict[str, Any]) -> None:
        with log_path.open("a", encoding="utf-8") as fh:
            if "error" in row:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                return
            for rec in row["records"]:
                rec = {**rec, **stamp, "in_flight_at_submit": row.get("in_flight_at_submit")}
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def tick(s: dict[str, Any]) -> None:
        log(f"[{time.strftime('%H:%M:%SZ', time.gmtime())}] tension-score {json.dumps(s)}")

    stats = bounded_run(
        batches(packs, cfg.batch_size),
        fn,
        k=width,
        log_append=append,
        decided_ids=lambda: decided,
        should_halt=should_halt,
        on_tick=tick,
        db_on_workers=False,
    )
    tick(stats.as_dict())
    return stats.as_dict()


class LogNotCertifiable(ValueError):
    pass


def assert_log_certifiable(
    records: Sequence[Mapping[str, Any]], *, door_root: str, config_sha: str
) -> None:
    """r2 MAJOR-1: the certification draw (PLAN C1) REFUSES a decision log any record of which was
    scored on a serve other than ``door_root`` or under a moved identity (``config_sha`` ≠ the ordinary
    one). Raises naming the first offenders; an empty log is refused too."""
    from km.claims.tension_adjudication.certified import record_serve_root

    if not records:
        raise LogNotCertifiable("an empty decision log cannot be drawn from")
    bad = [
        r.get("tension_id")
        for r in records
        if record_serve_root(dict(r)) != door_root or r.get("config_sha") != config_sha
    ]
    if bad:
        raise LogNotCertifiable(
            f"{len(bad)} record(s) were scored on an uncertified serve or under a moved identity "
            f"(first: {bad[:5]}); a certification draw never reads such a log"
        )


LABEL_GENUINE = "genuine"
LABEL_SPURIOUS = "spurious"


def evaluate_canaries(
    records: Sequence[Mapping[str, Any]], labels: Mapping[str, str]
) -> dict[str, Any]:
    """The canary reading. HALT on any DISMISS of a known-GENUINE canary (the worst failure).

    Replicate flips (the replicates' actions disagree) are REPORTED, never gating here: their (c)
    comes from the pilot emissions before any flips bar is pinned (r1 fold F-M6).
    """
    fd, flips, missed = [], [], []
    for r in records:
        lab = labels.get(r["tension_id"])
        if lab is None:
            continue
        acts = {V.action_of(v) for v in r.get("verdicts") or []}
        if len(acts) > 1:
            flips.append(r["tension_id"])
        if lab == LABEL_GENUINE and r["action"] == V.ACTION_DISMISS:
            fd.append(r["tension_id"])
        if lab == LABEL_SPURIOUS and r["action"] != V.ACTION_DISMISS:
            missed.append(r["tension_id"])
    scored = sum(1 for r in records if r["tension_id"] in labels)
    return {
        "scored": scored,
        "labelled": len(labels),
        "false_dismissals": fd,
        "flips": flips,
        "missed_spurious": missed,
        "halt": bool(fd) or scored < len(labels),
    }
