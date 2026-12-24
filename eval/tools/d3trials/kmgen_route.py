"""km-generate's own router verdict on every question of a T0 pack: the ``kmgen_route`` field gate A2 reads.

Card docs/plans/session-142/d3/TEST-CARD-T0-router.md section 5, pack item (2): "150 calls of the production router
prompt through the gateway (enable_thinking stated), on km-generate, not on d3". This tool makes exactly that call:
the router's own fallback classification, ``km.retrieval.router._classify`` (its messages, its max_tokens lever, its
temperature 0, its cache bust and ``thinking_kwargs(False)``, its verdict parser) — never a copy of the prompt. One
call per question, at the width of the running dispatcher's cap for the phase-resolved generation alias (PLANE.13;
``km.common.bounded_run.default_width``), or a smaller ``--width`` (never above that cap), every call self-admitted
by the shared client (PLANE.06), each gateway ledger row tagged ``purpose=d3-t0-kmgen-route``.

    python eval/tools/d3trials/kmgen_route.py --in <pack items.jsonl> --out <dir>/local-only/items-kmgen.jsonl \\
        --identity-out <dir>/kmgen-identity.json [--text-field question] [--id-field id] [--width K]

Output: every input row unchanged except ``kmgen_route`` set to ``point`` / ``synthesis``, or None for a call that
failed (its error class is counted; the T0 trial guard ``kmgen_route_on_every_row`` then trips: nothing is
repaired). The router's levers are read from km.toml (``cfg.toml``): no ``router.*`` key is admin-editable, so the
toml is what production reads, and no database is opened. The output path must sit under a ``local-only`` directory
(the rows carry question text). stdout carries counts only.

Session 143 lane s143-t0 (review REVIEW-d3cards-r3-fable MINOR-9 (i) and (ii)):

* SERVE IDENTITY. Gate A2's comparator is "km-generate as served that day", so the engine's serve identity
  (``km.common.serving.engine_serve_identity``: the gateway's route, then the engine's ``/v1/models``, ``/version`` and
  ``/metrics``; an identity read, not an inference call) is read at the start and at the end of the leg and written,
  with the UTC times, the width, the counts and the bracket verdict, to ``--identity-out`` (no text: committable). The
  bracket compares ``SERVE_IDENTITY_COMPARED_FIELDS`` only (``serve_extra`` is report-only, R-122-23): EQUAL, MOVED
  (a field read on both sides differs) or UNREAD (any compared field unread on either side). No start identity: no
  call is made (exit 4). MOVED or UNREAD at the end: the output is written and the leg is VOID (exit 3).
* SILENT FALL-OPEN. ``router.parse_verdict`` reads any reply without "synth" as ``point`` (grammar OFF) and any reply
  outside the choices as ``point`` (grammar ON), so an off-format reply is recorded as a verdict. The raw reply of
  every call is kept (a thin recorder around the shared client; ``router._classify`` still makes the call) in
  ``<out stem>.replies.jsonl`` beside the output (local-only), each with its :func:`reply_class`, and the classes are
  counted: ``exact`` (the trimmed reply IS the verdict word), ``normalized`` (the word after casefold and trimming
  quotes, asterisks and end punctuation), ``fall_toward_point`` (verdict point, reply neither: the silent fail-toward-
  point class), ``synthesis_inexact`` (verdict synthesis by the substring rule, reply not the word), ``error`` (no
  verdict) and ``unread`` (a classifier that gave no reply text: the tests' stand-ins only).

Exit statuses: 0 every row answered and the bracket EQUAL; 3 VOID (bracket MOVED or UNREAD; rows written); 4 REFUSED
before any call (output outside local-only, bad ids, a width outside 1..cap, no start identity); 5 one or more calls
failed (rows written with None; bracket EQUAL).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from km.common.jsonl import read_jsonl  # noqa: E402

ROUTES = ("point", "synthesis")
PURPOSE = "d3-t0-kmgen-route"
REPLY_CLASSES = ("exact", "normalized", "fall_toward_point", "synthesis_inexact", "error", "unread")
_TRIM = " \t\r\n\"'`*.,;:!?"

#: what a classifier may return: the verdict, or the verdict and the raw reply text it parsed
Verdict = str | tuple[str, str | None]


def reply_class(reply: str, verdict: str) -> str:
    """The pre-registered class of one raw reply given the verdict the router's parser made of it."""
    s = reply.strip()
    if s == verdict:
        return "exact"
    if s.casefold().strip().strip(_TRIM).strip() == verdict:
        return "normalized"
    return "fall_toward_point" if verdict == "point" else "synthesis_inexact"


def reply_counts(replies: list[dict[str, Any]]) -> dict[str, int]:
    return dict(sorted(Counter(r["reply_class"] for r in replies).items()))


class ReplyRecorder:
    """One call's stand-in for the shared client: ``generate`` delegates and keeps the reply (one per call)."""

    def __init__(self, llm: Any) -> None:
        self._llm = llm
        self.reply: str | None = None

    def generate(self, messages: list[dict], **kw: Any) -> str:
        out = self._llm.generate(messages, **kw)
        self.reply = out
        return out


def run(
    rows: list[dict[str, Any]],
    classify: Callable[[str], Verdict],
    width: int,
    *,
    text_field: str = "question",
    id_field: str = "id",
) -> tuple[list[dict[str, Any]], Counter[str], list[dict[str, Any]]]:
    """``classify(normalized question) -> verdict`` or ``(verdict, raw reply)``; at most ``width`` calls in flight.
    Returns the rows with ``kmgen_route`` set, the counts (verdicts and error classes) and one reply record per row
    (``id``, ``reply_class``, ``reply``)."""
    from km.retrieval.qlang import normalize_query

    if isinstance(width, bool) or not isinstance(width, int) or width < 1:
        raise ValueError(f"kmgen_route: width {width!r}")

    def one(r: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
        try:
            got = classify(normalize_query(str(r[text_field])))
        except Exception as exc:  # noqa: BLE001 — a failed call is counted, never retried here
            return None, type(exc).__name__, None
        v, reply = got if isinstance(got, tuple) else (got, None)
        if v not in ROUTES:
            return None, "verdict_not_a_route", reply
        return v, None, reply

    with ThreadPoolExecutor(max_workers=width, thread_name_prefix="kmgen-route") as ex:
        got = list(ex.map(one, rows))
    counts: Counter[str] = Counter()
    out: list[dict[str, Any]] = []
    replies: list[dict[str, Any]] = []
    for r, (v, err, reply) in zip(rows, got, strict=True):
        counts[v if v is not None else f"error:{err}"] += 1
        out.append({**r, "kmgen_route": v})
        if v is None:
            cls = "error"
        elif reply is None:
            cls = "unread"
        else:
            cls = reply_class(reply, v)
        replies.append({"id": r.get(id_field), "reply_class": cls, "reply": reply})
    return out, counts, replies


def bracket(start: dict[str, Any] | None, end: dict[str, Any] | None) -> dict[str, Any]:
    """The identity bracket over the compared serve fields: EQUAL, MOVED or UNREAD (an unread field is never equal)."""
    from km.common.serving import compare_serve_identity

    changed, unread = compare_serve_identity(start, end)
    if start is None or end is None or unread:
        verdict = "UNREAD"
    elif changed:
        verdict = "MOVED"
    else:
        verdict = "EQUAL"
    return {"verdict": verdict, "changed": changed, "unread": unread}


def _read_identity(alias: str) -> dict[str, Any] | None:
    """A seam: the engine serve identity of ``alias`` (never the cached llm.py reader: an end read must be fresh)."""
    from km.common import serving
    from km.common.config import load_config

    cfg = load_config()
    return serving.engine_serve_identity(
        alias, base_url=cfg.llm_base_url, api_key=cfg.llm_api_key, timeout_s=8.0
    )


def _live() -> tuple[str, int, str, str, Any]:
    """A seam: (alias, resolved cap, width source, note, classify) for the live leg."""
    from km.common.bounded_run import default_width
    from km.common.config import generate_model, load_config
    from km.common.llm import LLMClient
    from km.retrieval import router

    cfg = load_config()
    llm = LLMClient(cfg, purpose=PURPOSE)
    alias = generate_model(cfg)
    w = default_width([alias], dispatch_url=cfg.dispatch_url)

    def classify(q: str) -> tuple[str, str | None]:
        rec = ReplyRecorder(llm)
        v = router._classify(cast(LLMClient, rec), cfg.toml, q)
        return v, rec.reply

    return alias, w.k, w.source, w.note, classify


def _run_live(rows: list[dict[str, Any]], classify: Any, width: int, *, text_field: str) -> Any:
    """A seam: the leg itself (the tests stand a classifier in here)."""
    return run(rows, classify, width, text_field=text_field)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows),
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kmgen_route")
    ap.add_argument("--in", dest="inp", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--identity-out", required=True)
    ap.add_argument("--text-field", default="question")
    ap.add_argument("--id-field", default="id")
    ap.add_argument("--width", type=int, default=None, help="1..the dispatcher's cap")
    a = ap.parse_args(argv)
    out = Path(a.out).resolve()
    idf = Path(a.identity_out).resolve()
    if "local-only" not in out.parts:
        print(
            "REFUSED: --out must sit under a local-only directory (the rows carry text)",
            file=sys.stderr,
        )
        return 4
    rows = [dict(r) for r in read_jsonl(Path(a.inp))]
    ids = [r.get(a.id_field) for r in rows]
    if len(set(ids)) != len(ids) or any(not isinstance(i, str) or not i for i in ids):
        print("REFUSED: ids missing or repeated", file=sys.stderr)
        return 4

    alias, cap, source, note, classify = _live()
    k = cap if a.width is None else a.width
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= cap:
        print(f"REFUSED: width {a.width!r} is outside 1..{cap} (the resolved cap)", file=sys.stderr)
        return 4
    print(f"kmgen_route | alias {alias} width {k} cap {cap} source {source} note {note}")
    started_at = _now()
    start = _read_identity(alias)
    if start is None or start.get("unread_fields"):
        print(
            "REFUSED: km-generate's serve identity could not be read at the start: no call made",
            file=sys.stderr,
        )
        idf.parent.mkdir(parents=True, exist_ok=True)
        idf.write_text(
            json.dumps(
                {"alias": alias, "started_at": started_at, "start": start, "refused": True},
                sort_keys=True,
                indent=1,
            )
            + "\n",
            encoding="utf-8",
        )
        return 4
    print(
        f"kmgen_route | identity start root {start.get('root')} vllm {start.get('vllm_version')} "
        f"prefix_caching {start.get('enable_prefix_caching')}"
    )
    filled, counts, replies = _run_live(rows, classify, k, text_field=a.text_field)
    end = _read_identity(alias)
    ended_at = _now()
    br = bracket(start, end)
    out.parent.mkdir(parents=True, exist_ok=True)
    _write_jsonl(out, filled)
    _write_jsonl(out.with_name(out.stem + ".replies.jsonl"), replies)
    rc = reply_counts(replies)
    record = {
        "alias": alias,
        "purpose": PURPOSE,
        "started_at": started_at,
        "ended_at": ended_at,
        "width": {"k": k, "cap": cap, "source": source},
        "rows": len(rows),
        "counts": dict(sorted(counts.items())),
        "reply_counts": rc,
        "start": start,
        "end": end,
        "bracket": br,
    }
    idf.parent.mkdir(parents=True, exist_ok=True)
    idf.write_text(json.dumps(record, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    print(f"kmgen_route | rows {len(rows)} counts {dict(sorted(counts.items()))}")
    print(f"kmgen_route | reply classes {rc}")
    print(
        f"kmgen_route | identity bracket {br['verdict']} changed {br['changed']} unread {br['unread']}"
    )
    if br["verdict"] != "EQUAL":
        return 3
    return 0 if not any(key.startswith("error:") for key in counts) else 5


if __name__ == "__main__":
    raise SystemExit(main())
