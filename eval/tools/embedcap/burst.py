#!/usr/bin/env python3
"""Plan EMBEDCAP ROW 3 — the ingestion embed-engine driver: ``probe-visual`` and ``burst``.

Plan: eval/reports/session-122/plans/embedcap/PLAN.txt, ROW 3 (and rehearsal steps 1-3, section 2).
Owner rulings it is built to: R-122-24 (embedding requests carry the serve's max-num-seqs, ONE
request in flight per ingestion embed engine — "SERIAL per engine"), R-122-23 (never rely on
gpu_memory_utilization: printed, never a void), R-122-38 (production text requests carry no
per-request sentinels), R-118-26 (no NEW host-direct inference call: every embed goes through
``km.common.llm.LLMClient`` and the dispatcher).

Modes
-----
``probe-visual`` (ROW 2 gate, rehearsal step 1). Embeds 8 figure crops one at a time through the
production path (``LLMClient.embed_visual_image``), then posts the PRE-REGISTERED candidate
multi-image bodies (:data:`CANDIDATES`, shape B first) through ``LLMClient._post`` to the
``/vllm/embeddings`` passthrough at the DISPATCHER base — the hop the committed gateway-direct
readings (session-122 visual-batch/probe.json, sentinel/imagebatch-2000.json) never crossed. It
stops at the first ACCEPTED candidate. A candidate is accepted only on HTTP 200, exactly 8 vectors
ordered by index, per slot ``cos(multi_i, single_i) >= 0.999`` AND ``argmax_j = i``, AND the
known-worse controls computed on the SAME response behave (the permuted slot mapping must flag
exactly the swapped slots; else ``ACCEPT_CONTROLS_FAILED``, not accepted). Then ONE
over-window crop inside an 8-conversation shape-B body: its status is RECORDED
(a 200 means that crop was not over-window — a reading, never an expectation). Every hand-built
body carries the OI-607 cache key.

``burst`` (ROW 4 B1, rehearsal steps 2-3). Legs ``text-ruled`` (``embed_texts`` of 60 synthetic
strings at the SHIPPED ``[extraction].embed_batch`` — the driver passes no batch size, so the
deployed client decides the request shape), ``text-single`` (one input, the regen_pages shape) and
``visual`` (``--visual-branch M``: ``LLMClient.embed_visual_images`` groups of 8, a ROW 2
deliverable; ``B``: single images). Default width = the dispatcher cap read from ``/status``
(``km.common.bounded_run.default_width``) — 1 on each ingestion embed engine after the ROW 1/2
lever commit, i.e. SERIAL BY RULING (R-122-24), not an OI-390 defect. An explicit ``--width`` (an
int, or ``cap+N`` for the B1 deliberate over-subscription) is logged as source ``explicit`` WITH
its ``--width-reason``. ``--once`` makes exactly one call per leg (rehearsal step 2's first plane
call). In-flight is printed every second beside the dispatcher's ``running`` / ``used`` /
``waiting`` per target engine (``running`` is the field that separates a binding cap from an exempt
engine — s123 pre-exec review MINOR-1). Every HTTP request's input count (and sentinel count) is
recorded by an httpx request hook: the request shape the deployed client really sent.

Guards (refusals exit 2)
------------------------
* ``current_database()`` of the DSN the process resolves must not be ``km`` (OI-527: a failed embed
  batch commits an ``inline_failed`` row through ``get_engine()`` to whatever DSN is set; an UNSET
  ``KM_DATABASE_URL`` falls back to /etc/km/env = production ``km`` and is refused the same way).
* ``[system].phase`` must be ``ingestion`` (the aliases this driver targets).
* The client must carry a dispatcher URL (``KM_DISPATCH_URL``): without it ``_gateway_root`` is the
  gateway and the probe would re-read what the gateway-direct runs already proved.

Serve identity: the FULL ``km.common.serving.engine_serve_identity`` record of every target alias is
printed at start and end (OI-598). VOID on a move of :data:`VOID_KEYS` (the w9d_reattest
IDENTITY_STOP_KEYS lineage); ``serve_extra`` (gpu_memory_utilization included) is printed and NEVER
voids (R-122-23). ⚠ That reader resolves the alias's engine through the gateway's ``/model/info``
and then GETs ``/v1/models``, ``/version`` and ``/metrics`` on the ENGINE — the shared identity
reader every existing identity door uses; it is the only source of ``cache_dtype`` /
``vllm_version`` today and is listed for the W9-G host-direct inventory (no inference call is made
host-direct). ``--no-identity`` skips it (the run is then marked identity UNREAD).

Outputs under ``--out`` (counts only — no vectors, no image bytes, no corpus text; crops by sha256):
``report.json``, ``calls.jsonl`` (one row per leg call: start/end UTC, pid, leg, n_inputs, ok,
error class), ``samples-dispatch.jsonl`` (1 s), ``identity-start.json`` / ``identity-end.json``.
Stop rule: any failed call stops every leg (no automatic retry beyond the client's own).
Exit codes: 0 ok, 1 a call failed, 2 a guard refused, 3 serve-guard VOID, 4 serve guard requested but UNREAD.

Usage::

    python eval/tools/embedcap/burst.py --mode probe-visual --out <run-root>/probe-visual [--dry-run]
    python eval/tools/embedcap/burst.py --mode burst --leg text-ruled --leg text-single \\
        --leg visual --visual-branch M --once --out <run-root>/step2
    python eval/tools/embedcap/burst.py --mode burst --leg text-ruled --width cap+8 \\
        --width-reason "B1 deliberate over-subscription" --seconds 120 --out <run-root>/b1-text

Width is PER LEG: two legs on one alias in one invocation each get W threads (``--leg text-ruled
--leg text-single --width cap+8`` puts 2 x W on the text engine). A B1 "W = cap + 8 per alias"
burst therefore runs ONE leg per alias per invocation.
"""

from __future__ import annotations

import argparse
import base64
import glob
import hashlib
import json
import math
import mimetypes
import os
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from km.common.bounded_run import WidthReading, default_width

TEXT_ALIAS = "km-embed-text-ingestion"
VISUAL_ALIAS = "km-embed-visual-ingestion"
#: OI-363 gateway-ledger purpose stamped on every request this driver makes.
PURPOSE = "embedcap-burst"
#: The visual serve's owner-stated --max-num-seqs (R-122-23) = images per multi-image body.
GROUP = 8
#: The C2b bar (``[embeddings].integrity_sentinel_cos_min``) the plan's ROW 2 gate reuses.
COS_BAR = 0.999
#: The pinned visual dimension (migration 0002) when the toml carries none.
DEFAULT_VISUAL_DIM = 1024
#: The production image instruction (``km.common.llm.VISUAL_IMAGE_INSTRUCTION``), restated so
#: the candidate bodies are pre-registered in THIS source; a test pins the two equal.
VISUAL_IMAGE_INSTRUCTION = "Represent the image."
#: OI-57 / OI-607: the LiteLLM cache buster every body carries.
CACHE_KEY: dict[str, Any] = {"no-cache": True}
#: Figure crops the production visual arm embeds (``chunks.image_path``), and the byte bound the
#: session-122 imagebatch run used to stay under the window.
CROPS_GLOB = "/srv/km/derived/pages/*/*-f*.png"
CROP_MAX_BYTES = 400_000
#: km-embed-visual-ingestion's served max_model_len (plan section 0; session-122 p01/p03 read) and
#: the pixels one Qwen3-VL vision token covers — used ONLY to choose the over-window crop.
VISUAL_WINDOW_TOKENS = 16384
PIXELS_PER_TOKEN = 32 * 32
OVER_WINDOW_PIXELS = VISUAL_WINDOW_TOKENS * PIXELS_PER_TOKEN
#: The w9d_reattest IDENTITY_STOP_KEYS lineage (plan ROW 3, NIT-2 folded): a move voids the run.
VOID_KEYS = ("root", "max_model_len", "cache_dtype", "vllm_version", "enable_prefix_caching")
LEGS = ("text-ruled", "text-single", "visual")
#: Exit codes: 0 ok; 1 a call failed (stop rule); 2 a guard refused; 3 serve-guard VOID;
#: 4 serve guard requested but UNREAD (no evidence the serve held still).
RC_VOID = 3
RC_IDENTITY_UNREAD = 4
N_RULED_TEXTS = 60


class Refusal(RuntimeError):
    """A guard refused the run (exit 2)."""


def _utc() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


# ===================================================================================== guards


def assert_lane_database(read_db: Callable[[], str]) -> str:
    """Refuse ``km`` and an unreachable database; return the name the SERVER reports."""
    try:
        name = str(read_db() or "")
    except Exception as exc:  # noqa: BLE001 — any connect/auth fault is a refusal
        raise Refusal(
            f"cannot reach the database the process resolves: {type(exc).__name__}: {exc}"
        ) from exc
    if name == "km":
        raise Refusal(
            "refusing: current_database() is `km`. A failed embed batch commits an inline_failed "
            "row to whatever DSN is set (OI-527); export KM_DATABASE_URL at a throwaway lane DB "
            "(an UNSET variable falls back to /etc/km/env = production km)"
        )
    if not name:
        raise Refusal("current_database() returned nothing")
    return name


def assert_ingestion_phase(toml: dict) -> None:
    from km.common.config import system_phase

    phase = system_phase(toml)
    if phase != "ingestion":
        raise Refusal(
            f"[system].phase is {phase!r}: this driver targets the ingestion embed aliases "
            f"({TEXT_ALIAS}, {VISUAL_ALIAS})"
        )


def assert_dispatched(client: Any) -> str:
    url = getattr(client, "dispatch_url", None)
    if not url:
        raise Refusal(
            "no dispatcher URL (KM_DISPATCH_URL): every call must self-admit at km-dispatch "
            "/acquire, and probe-visual exists to read the dispatcher hop"
        )
    return str(url)


# ===================================================================================== width


def resolve_width(
    alias: str,
    spec: str | None,
    reason: str | None,
    *,
    fetch: Callable[[str], dict | None] | None = None,
    dispatch_url: str | None = None,
) -> WidthReading:
    """Default = the dispatcher cap (``default_width``); ``N`` or ``cap+N`` = explicit + reason."""
    if spec is None:
        return default_width([alias], dispatch_url=dispatch_url, fetch=fetch, fallback=1)
    if not reason:
        raise Refusal("an explicit --width needs a --width-reason (logged with the width)")
    spec = spec.strip()
    if spec.startswith("cap+"):
        tail = spec[len("cap+") :]
        if not tail.isdigit():
            raise Refusal(f"malformed width {spec!r}: expected cap+<N>")
        read = default_width([alias], dispatch_url=dispatch_url, fetch=fetch, fallback=0)
        if read.source != "dispatch" or read.k < 1:
            raise Refusal(
                f"cannot read the dispatcher cap for {alias} ({read.note}); cap+N needs it"
            )
        k = read.k + int(tail)
        note = f"cap {read.k} + {tail} = {k}: {reason}"
    else:
        if not spec.isdigit() or int(spec) < 1:
            raise Refusal(f"malformed width {spec!r}: expected a positive int or cap+<N>")
        k = int(spec)
        note = f"{k}: {reason}"
        # Recorded, never binding: the header keeps what the dispatcher reported (NIT-2).
        read = default_width([alias], dispatch_url=dispatch_url, fetch=fetch, fallback=0)
    base = default_width([alias], requested=k)
    return WidthReading(
        k=base.k,
        source="explicit",
        aliases=base.aliases,
        caps=dict(read.caps),
        dispatch_url=read.dispatch_url,
        note=f"explicit width {note}",
    )


# ===================================================================================== identity


def compare_identity(start: dict | None, end: dict | None) -> dict[str, Any]:
    """``PASS`` / ``VOID`` (a :data:`VOID_KEYS` move) / ``UNREAD`` (a void key unreadable)."""
    if not isinstance(start, dict) or not isinstance(end, dict):
        return {"verdict": "UNREAD", "changed": {}, "unread": list(VOID_KEYS)}
    changed: dict[str, list[Any]] = {}
    unread: list[str] = []
    for key in VOID_KEYS:
        a, b = start.get(key), end.get(key)
        if a is None or b is None:
            unread.append(key)
        elif a != b:
            changed[key] = [a, b]
    verdict = "VOID" if changed else ("UNREAD" if unread else "PASS")
    return {
        "verdict": verdict,
        "changed": changed,
        "unread": unread,
        # R-122-23: REPORT-ONLY, never a void.
        "serve_extra_changed": start.get("serve_extra") != end.get("serve_extra"),
    }


# ===================================================================================== scoring


def _unit(v: Sequence[float]) -> list[float]:
    n = math.sqrt(sum(float(x) * float(x) for x in v))
    return [float(x) / n for x in v] if n else [0.0 for _ in v]


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def score_multi(multi: Sequence[Sequence[float]], refs: Sequence[Sequence[float]]) -> dict:
    """The ROW 2 accept rule over one multi-image response against the single-image references."""
    n = len(multi)
    out: dict[str, Any] = {"n_vectors": n, "n_expected": len(refs), "bad_slots": []}
    if n == 1 and len(refs) > 1:
        out["verdict"] = "REJECT_FUSED"
        return out
    if n != len(refs):
        out["verdict"] = "REJECT_COUNT"
        return out
    um = [_unit(v) for v in multi]
    ur = [_unit(v) for v in refs]
    own_min, margin_min = 1.0, 1.0
    bad: list[int] = []
    for i, v in enumerate(um):
        sims = [_dot(v, r) for r in ur]
        own = sims[i]
        best_other = max(s for j, s in enumerate(sims) if j != i) if len(sims) > 1 else -1.0
        own_min = min(own_min, own)
        margin_min = min(margin_min, own - best_other)
        argmax = max(range(len(sims)), key=lambda j: sims[j])
        if argmax != i or own < COS_BAR:
            bad.append(i)
    out.update(
        {
            "bad_slots": bad,
            "own_cos_min": own_min,
            "own_minus_best_other_min": margin_min,
            "verdict": "REJECT_SLOTS" if bad else "ACCEPT",
        }
    )
    return out


def run_controls(multi: Sequence[Sequence[float]], refs: Sequence[Sequence[float]]) -> dict:
    """Known-worse controls on the SAME response: slots 2/5 swapped must flag exactly [2, 5]; the
    mean of the slots as ONE vector must read REJECT_FUSED. ``controls_ok`` False = the scorer
    cannot see a permutation on this response (it is then no evidence)."""
    perm = list(multi)
    if len(perm) > 5:
        perm[2], perm[5] = perm[5], perm[2]
    flags = score_multi(perm, refs)["bad_slots"]
    dim = len(multi[0]) if multi else 0
    fused = [[sum(float(v[d]) for v in multi) / max(1, len(multi)) for d in range(dim)]]
    fused_verdict = score_multi(fused, refs)["verdict"]
    return {
        "permuted_flags": flags,
        "fused_verdict": fused_verdict,
        "controls_ok": flags == [2, 5] and fused_verdict == "REJECT_FUSED",
    }


# ===================================================================================== bodies


def _conv(uri: str) -> list[dict]:
    return [
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": uri}},
                {"type": "text", "text": VISUAL_IMAGE_INSTRUCTION},
            ],
        }
    ]


def _body(payload: dict, dimensions: int) -> dict:
    return {"model": VISUAL_ALIAS, **payload, "dimensions": dimensions, "cache": dict(CACHE_KEY)}


def _shape_b(uris: Sequence[str], dimensions: int = DEFAULT_VISUAL_DIM) -> dict:
    return _body({"messages": [_conv(u) for u in uris]}, dimensions)


def _shape_a(uris: Sequence[str], dimensions: int = DEFAULT_VISUAL_DIM) -> dict:
    parts = [{"type": "image_url", "image_url": {"url": u}} for u in uris]
    content = [*parts, {"type": "text", "text": VISUAL_IMAGE_INSTRUCTION}]
    return _body({"messages": [{"role": "user", "content": content}]}, dimensions)


def _shape_c(uris: Sequence[str], dimensions: int = DEFAULT_VISUAL_DIM) -> dict:
    return _body(
        {
            "input": [
                [
                    {"type": "image_url", "image_url": {"url": u}},
                    {"type": "text", "text": VISUAL_IMAGE_INSTRUCTION},
                ]
                for u in uris
            ]
        },
        dimensions,
    )


def _shape_d(uris: Sequence[str], dimensions: int = DEFAULT_VISUAL_DIM) -> dict:
    return _body(
        {"input": [{"type": "image_url", "image_url": {"url": u}} for u in uris]}, dimensions
    )


#: PRE-REGISTERED candidate multi-image bodies, tried in THIS order (plan ROW 2 gate / ROW 3 r5:
#: shape B first — the shape session 122 read gateway-direct as 8 ordered per-conversation
#: vectors). A is the fused-vector shape (a named REJECT, kept so the classifier meets it live if B
#: is refused); C / D are the vLLM pooling API's ``input`` list forms (500 gateway-direct).
CANDIDATES: tuple[tuple[str, Callable[..., dict]], ...] = (
    ("B_list_of_conversations", _shape_b),
    ("A_one_turn_many_images", _shape_a),
    ("C_input_multimodal_lists", _shape_c),
    ("D_input_image_parts", _shape_d),
)


def single_body(uri: str, *, dimensions: int = DEFAULT_VISUAL_DIM) -> dict:
    """The production single-image body (``embed_visual_image``) plus the cache key."""
    return _body({"messages": _conv(uri)}, dimensions)


# ===================================================================================== probe-visual

Poster = Callable[[dict], tuple[int, "list[list[float]] | None"]]


def probe_visual(
    uris: Sequence[str],
    over_uri: str,
    *,
    post: Poster,
    single: Callable[[int], list[float]] | None = None,
    dimensions: int = DEFAULT_VISUAL_DIM,
) -> dict[str, Any]:
    """Rehearsal step 1. ``single(i)`` embeds image ``i`` alone (production path); without it the
    single-image body is posted through ``post``. Counts only in the returned report."""
    if len(uris) != GROUP:
        raise Refusal(f"probe-visual needs exactly {GROUP} crops, got {len(uris)}")
    refs: list[list[float]] = []
    for i, uri in enumerate(uris):
        if single is not None:
            refs.append(single(i))
        else:
            status, vecs = post(single_body(uri, dimensions=dimensions))
            if status != 200 or not vecs:
                raise Refusal(f"single-image reference {i} answered {status}; no reference set")
            refs.append(vecs[0])
    report: dict[str, Any] = {
        "n_singles": len(refs),
        "single_dims": sorted({len(r) for r in refs}),
        "candidates": [],
        "not_tried": [],
        "accepted": None,
    }
    for idx, (name, build) in enumerate(CANDIDATES):
        status, vecs = post(build(list(uris), dimensions))
        row: dict[str, Any] = {"name": name, "status": status}
        if status != 200 or vecs is None:
            row.update({"verdict": "REJECT_STATUS", "n_vectors": None})
        else:
            s = score_multi(vecs, refs)
            row.update(
                {
                    "verdict": s["verdict"],
                    "n_vectors": s["n_vectors"],
                    "n_bad_slots": len(s["bad_slots"]),
                    "bad_slots": s["bad_slots"],
                    "own_cos_min": s.get("own_cos_min"),
                    "own_minus_best_other_min": s.get("own_minus_best_other_min"),
                }
            )
            if s["verdict"] == "ACCEPT":
                # The permuted-mapping must-fail clause is PART of acceptance (branch review
                # MINOR-3): an ACCEPT whose controls fail is no evidence and is not accepted.
                controls = run_controls(vecs, refs)
                row["controls"] = controls
                if controls["controls_ok"]:
                    report["controls"] = controls
                    report["accepted"] = name
                else:
                    row["verdict"] = "ACCEPT_CONTROLS_FAILED"
        report["candidates"].append(row)
        if report["accepted"]:
            report["not_tried"] = [
                {"name": n, "verdict": "NOT_TRIED"} for n, _b in CANDIDATES[idx + 1 :]
            ]
            break
    ow_uris = [*uris[: GROUP - 1], over_uri]
    status, vecs = post(_shape_b(ow_uris, dimensions))
    n_vec = len(vecs) if vecs is not None else None
    if status == 200:
        reading = f"status 200 with {n_vec} vectors: this crop was NOT over-window on this serve"
    else:
        reading = f"status {status}: the whole 8-conversation body failed"
    report["over_window"] = {
        "status": status,
        "n_conversations": len(ow_uris),
        "position": GROUP - 1,
        "n_vectors": n_vec,
        "reading": reading,
    }
    return report


# ===================================================================================== counts only


def assert_counts_only(obj: Any, path: str = "$") -> None:
    """Refuse a vector-like numeric list (>= 64 numbers) or a data URI anywhere in ``obj``."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert_counts_only(v, f"{path}.{k}")
    elif isinstance(obj, list | tuple):
        if len(obj) >= 64 and all(isinstance(x, int | float) for x in obj):
            raise Refusal(f"{path}: a {len(obj)}-number list looks like a vector — counts only")
        for i, v in enumerate(obj):
            assert_counts_only(v, f"{path}[{i}]")
    elif isinstance(obj, str) and obj.startswith("data:"):
        raise Refusal(f"{path}: a data URI in a report — counts only")


def write_report(path: Path, report: dict) -> None:
    assert_counts_only(report)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1, sort_keys=True, default=str) + "\n", "utf-8")


# ===================================================================================== inputs

_W1 = ("amber", "brisk", "coastal", "dusty", "elastic", "frozen", "granular")
_W2 = (
    "valve", "ledger", "orchard", "turbine", "harbour", "lantern",
    "quarry", "satchel", "meadow", "furnace", "compass",
)  # fmt: skip
_W3 = (
    "drifts", "settles", "rotates", "glows", "cracks", "hums", "folds",
    "tilts", "sinks", "flickers", "rattles", "swells", "fades",
)  # fmt: skip
_W4 = (
    "northward", "slowly", "at noon", "underground", "by the river", "twice", "in winter",
    "near the gate", "after rain", "quietly", "on schedule", "overnight", "uphill",
    "at dusk", "in silence", "downstream", "eastward",
)  # fmt: skip


def synthetic_texts(n: int = N_RULED_TEXTS) -> list[str]:
    """``n`` distinct synthetic sentences (no corpus text). The index recurs every few words, so
    no two strings share a 6-word window; the word choices differ, so no two are near-twins."""
    out = []
    for i in range(n):
        out.append(
            f"probe {i} the {_W1[i % 7]} {_W2[i % 11]} {i} {_W3[i % 13]} {_W4[i % 17]} item {i}"
        )
    return out


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _pil_dims(p: Path) -> tuple[int, int]:
    from PIL import Image

    with Image.open(p) as im:
        w, h = im.size
    return int(w), int(h)


def file_record(p: Path, *, dims_reader: Callable[[Path], tuple[int, int]] = _pil_dims) -> dict:
    w, h = dims_reader(p)
    return {"sha256": _sha256_file(p), "bytes": p.stat().st_size, "dims": [w, h]}


def select_crops(paths: Iterable[Path], *, n: int = GROUP, max_bytes: int = CROP_MAX_BYTES) -> list:
    """``n`` crops under ``max_bytes``, evenly spaced over the sorted path list (deterministic)."""
    eligible = sorted({Path(p) for p in paths if Path(p).stat().st_size < max_bytes}, key=str)
    if len(eligible) < n:
        raise Refusal(f"only {len(eligible)} crops under {max_bytes} bytes; need {n}")
    step = max(1, len(eligible) // n)
    return eligible[::step][:n]


def estimated_vision_tokens(w: int, h: int) -> int:
    """Pre-resize vision tokens of a ``w`` x ``h`` image: one token per 32 x 32 pixels (Qwen3-VL:
    16-px patches, 2 x 2 spatial merge). An ESTIMATE used only to choose the over-window crop."""
    return (w * h) // PIXELS_PER_TOKEN


def pick_over_window(
    paths: Iterable[Path], *, dims_reader: Callable[[Path], tuple[int, int]] = _pil_dims
) -> tuple[Path, int]:
    """``(crop, estimated tokens)``: the SMALLEST crop whose estimated vision tokens exceed the
    visual window (:data:`VISUAL_WINDOW_TOKENS`) — the least-confounded over-window image (a
    many-MB page render could fail on body size instead) — ties by path; when no crop exceeds the
    window, the largest crop. Whatever the serve answers is RECORDED, never expected."""
    sized = []
    for p in paths:
        p = Path(p)
        w, h = dims_reader(p)
        sized.append((estimated_vision_tokens(w, h), str(p), p))
    if not sized:
        raise Refusal("no crop to pick an over-window image from")
    above = sorted(t for t in sized if t[0] > VISUAL_WINDOW_TOKENS)
    est, _s, pick = above[0] if above else max(sized)
    return pick, est


def _data_uri(p: Path) -> str:
    mime = mimetypes.guess_type(p.name)[0] or "image/png"
    return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode()


# ===================================================================================== shape capture


class ShapeRecorder:
    """An httpx REQUEST hook: per model, the number of requests, a histogram of inputs per request
    and the sentinel count — the shape the deployed client actually SENT."""

    def __init__(self, sentinel: str) -> None:
        self.sentinel = sentinel
        self._lock = threading.Lock()
        self._by_model: dict[str, dict[str, Any]] = {}

    def _on_request(self, request: httpx.Request) -> None:
        if request.method != "POST" or not request.url.path.endswith("/embeddings"):
            return
        try:
            body = json.loads(request.content or b"{}")
        except (ValueError, httpx.RequestNotRead):
            return
        if not isinstance(body, dict):
            return
        model = str(body.get("model") or "?")
        n_sent = 0
        if "input" in body:
            inputs = body["input"]
            items = inputs if isinstance(inputs, list) else [inputs]
            n = len(items)
            n_sent = sum(1 for x in items if x == self.sentinel)
        elif isinstance(body.get("messages"), list):
            msgs = body["messages"]
            n = len(msgs) if msgs and isinstance(msgs[0], list) else 1
        else:
            return
        with self._lock:
            row = self._by_model.setdefault(
                model, {"requests": 0, "inputs_hist": {}, "sentinels": 0}
            )
            row["requests"] += 1
            row["inputs_hist"][str(n)] = row["inputs_hist"].get(str(n), 0) + 1
            row["sentinels"] += n_sent

    def hooks(self) -> dict[str, list[Callable[[httpx.Request], None]]]:
        return {"request": [self._on_request]}

    def attach(self, client: httpx.Client) -> None:
        hooks = client.event_hooks
        hooks.setdefault("request", []).append(self._on_request)
        client.event_hooks = hooks

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return json.loads(json.dumps(self._by_model))


# ===================================================================================== burst


@dataclass
class InFlight:
    lock: threading.Lock = field(default_factory=threading.Lock)
    by_leg: dict[str, int] = field(default_factory=dict)

    def add(self, leg: str, d: int) -> int:
        with self.lock:
            self.by_leg[leg] = self.by_leg.get(leg, 0) + d
            return self.by_leg[leg]

    def read(self) -> dict[str, int]:
        with self.lock:
            return dict(self.by_leg)


def _error_class(exc: BaseException) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTPStatusError:{exc.response.status_code}"
    return type(exc).__name__


def run_burst(
    leg_name: str,
    leg: Callable[[], Any],
    *,
    width: int,
    seconds: float,
    once: bool,
    log_call: Callable[[dict], None],
    stop: threading.Event | None = None,
    gauge: InFlight | None = None,
) -> dict[str, Any]:
    """``width`` threads call ``leg`` until ``seconds`` elapse (or ONE call with ``once``). Any
    failure sets ``stop`` (shared across legs) — the stop rule, no automatic retry."""
    stop = stop or threading.Event()
    gauge = gauge or InFlight()
    lock = threading.Lock()
    stats: dict[str, Any] = {
        "leg": leg_name,
        "width": width,
        "calls": 0,
        "errors": 0,
        "max_in_flight": 0,
        "inputs": 0,
        "dims": [],
        "stopped": False,
    }
    deadline = time.monotonic() + seconds
    budget = [1] if once else None

    def one() -> bool:
        if budget is not None:
            with lock:
                if budget[0] <= 0:
                    return False
                budget[0] -= 1
        now = gauge.add(leg_name, 1)
        with lock:
            stats["max_in_flight"] = max(stats["max_in_flight"], now)
        row: dict[str, Any] = {"leg": leg_name, "start": _utc(), "pid": os.getpid()}
        try:
            res = leg()
            if isinstance(res, int):
                n, dims = res, []
            else:
                n, dims = len(res), sorted({len(v) for v in res})
            row.update({"ok": True, "n_inputs": n, "dims": dims})
        except Exception as exc:  # noqa: BLE001 — recorded, then the stop rule
            row.update({"ok": False, "n_inputs": None, "error": _error_class(exc)})
            stop.set()
        finally:
            gauge.add(leg_name, -1)
        row["end"] = _utc()
        with lock:
            stats["calls"] += 1
            if row["ok"]:
                stats["inputs"] += row["n_inputs"]
                stats["dims"] = sorted(set(stats["dims"]) | set(row["dims"]))
            else:
                stats["errors"] += 1
        log_call(row)
        return row["ok"]

    def worker() -> None:
        while not stop.is_set() and time.monotonic() < deadline:
            if not one():
                return

    if once:
        one()
    else:
        threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, width))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    stats["stopped"] = stop.is_set()
    return stats


def visual_leg(client: Any, branch: str, paths: Sequence[Path], *, dimensions: int) -> Any:
    """One visual call in the ROW 2 branch's shape: M = one multi-image body of up to 8 crops
    (``embed_visual_images``, a ROW 2 deliverable); B = one single-image request."""
    if branch == "M":
        fn = getattr(client, "embed_visual_images", None)
        if fn is None:
            raise Refusal(
                "branch M needs LLMClient.embed_visual_images, built by plan EMBEDCAP ROW 2 "
                "(lane ec-a) — not on this checkout"
            )
        return fn(list(paths[:GROUP]), dimensions=dimensions)
    if branch == "B":
        return [client.embed_visual_image(paths[0], dimensions=dimensions)]
    raise Refusal(f"unknown visual branch {branch!r} (M or B)")


# ===================================================================================== main


@dataclass
class Seams:
    """Injection points; ``None`` = the production reader."""

    read_db: Callable[[], str] | None = None
    fetch_status: Callable[[str], dict | None] | None = None
    identity: Callable[[str], dict | None] | None = None
    make_client: Callable[..., Any] | None = None
    dims_reader: Callable[[Path], tuple[int, int]] | None = None
    dispatch_url: str | None = None
    toml: dict | None = None


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    ap.add_argument("--mode", required=True, choices=("probe-visual", "burst"))
    ap.add_argument("--out", required=True, type=Path, help="run directory (outputs; counts only)")
    ap.add_argument(
        "--dry-run", action="store_true", help="print width, DSN, inputs; no plane call"
    )
    ap.add_argument("--pidfile", type=Path, help="this process writes its own pid here first")
    ap.add_argument("--leg", action="append", choices=LEGS, help="burst legs (repeatable)")
    ap.add_argument("--visual-branch", choices=("M", "B"), help="ROW 2 branch for the visual leg")
    ap.add_argument("--width", help="explicit width per leg: N or cap+N (needs --width-reason)")
    ap.add_argument("--width-reason")
    ap.add_argument("--seconds", type=float, default=120.0)
    ap.add_argument("--once", action="store_true", help="exactly one call per leg (step 2)")
    ap.add_argument("--crops-glob", default=CROPS_GLOB)
    ap.add_argument("--over-window", type=Path, help="override the over-window crop pick")
    ap.add_argument("--sample-seconds", type=float, default=1.0)
    ap.add_argument("--read-timeout-s", type=float, default=600.0)
    ap.add_argument("--no-identity", action="store_true", help="skip the serve-identity reads")
    return ap


def _alias_of(leg: str) -> str:
    return VISUAL_ALIAS if leg == "visual" else TEXT_ALIAS


def _visual_dim(toml: dict) -> int:
    emb = toml.get("embeddings", {}) or {}
    return int(emb.get("visual_dim", 0) or 0) or int(
        emb.get("visual_dim_provisional", DEFAULT_VISUAL_DIM)
    )


def _default_read_db(cfg: Any) -> Callable[[], str]:
    def read() -> str:
        from sqlalchemy import text

        from km.common.db import make_engine

        eng = make_engine(cfg)
        try:
            with eng.connect() as conn:
                return str(conn.execute(text("select current_database()")).scalar() or "")
        finally:
            eng.dispose()

    return read


def _default_identity(cfg: Any) -> Callable[[str], dict | None]:
    def read(alias: str) -> dict | None:
        from km.common.serving import engine_serve_identity

        return engine_serve_identity(alias, base_url=cfg.llm_base_url, api_key=cfg.llm_api_key)

    return read


def _engine_view(snap: dict | None, aliases: Iterable[str]) -> dict[str, Any]:
    engines = (snap or {}).get("engines") or {}
    out: dict[str, Any] = {}
    for a in aliases:
        e = engines.get(a) if isinstance(engines, dict) else None
        if isinstance(e, dict):
            out[a] = {k: e.get(k) for k in ("running", "used", "waiting", "cap", "exempt", "down")}
        else:
            out[a] = None
    return out


def main(argv: Sequence[str] | None = None, *, seams: Seams | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.pidfile:
        args.pidfile.parent.mkdir(parents=True, exist_ok=True)
        args.pidfile.write_text(f"{os.getpid()}\n", encoding="utf-8")
    seams = seams or Seams()
    try:
        return _run(args, seams)
    except Refusal as exc:
        print(f"REFUSED: {exc}", flush=True)
        return 2


def _run(args: argparse.Namespace, seams: Seams) -> int:
    from km.dispatch.status import fetch_status

    cfg: Any = None
    if seams.toml is None or seams.read_db is None or seams.identity is None:
        from km.common.config import load_config

        cfg = load_config()
    toml = seams.toml if seams.toml is not None else cfg.toml
    dispatch_url = seams.dispatch_url if seams.dispatch_url is not None else cfg.dispatch_url
    fetch = seams.fetch_status or fetch_status
    dims_reader = seams.dims_reader or _pil_dims
    identity = seams.identity or _default_identity(cfg)
    read_db = seams.read_db or _default_read_db(cfg)

    assert_ingestion_phase(toml)

    assert_dispatched(SimpleNamespace(dispatch_url=dispatch_url))
    database = assert_lane_database(read_db)
    dim = _visual_dim(toml)

    crops: list[Path] = []
    over: Path | None = None
    vis_paths: list[Path] = []
    widths: dict[str, WidthReading] = {}
    out: Path = args.out
    if (out / "report.json").exists():
        raise Refusal(f"{out}/report.json exists — a run directory is never overwritten")

    header: dict[str, Any] = {
        "tool": "eval/tools/embedcap/burst.py",
        "mode": args.mode,
        "pid": os.getpid(),
        "started_utc": _utc(),
        "database": database,
        "dispatch_url": dispatch_url,
        "embed_batch_shipped": (toml.get("extraction") or {}).get("embed_batch"),
        "visual_dim": dim,
        "dry_run": bool(args.dry_run),
    }

    if args.mode == "probe-visual":
        all_crops = [Path(p) for p in sorted(glob.glob(args.crops_glob))]
        if args.over_window:
            over = args.over_window
            ow_w, ow_h = dims_reader(over)
            over_est, over_rule = estimated_vision_tokens(ow_w, ow_h), "--over-window"
        else:
            over, over_est = pick_over_window(all_crops, dims_reader=dims_reader)
            over_rule = (
                f"smallest crop with estimated vision tokens > {VISUAL_WINDOW_TOKENS} "
                "(32x32 px per token), else the largest"
            )
        crops = select_crops([p for p in all_crops if p != over])
        header["inputs"] = {
            "crops": [file_record(p, dims_reader=dims_reader) for p in crops],
            "over_window": {
                **file_record(over, dims_reader=dims_reader),
                "rule": over_rule,
                "estimated_vision_tokens": over_est,
            },
            "crops_eligible_rule": f"sorted, < {CROP_MAX_BYTES} bytes, evenly spaced",
        }
        header["candidate_order"] = [n for n, _b in CANDIDATES]
        header["width"] = {"k": 1, "source": "probe", "note": "one request at a time"}
        aliases = [VISUAL_ALIAS]
    else:
        legs = list(dict.fromkeys(args.leg or []))
        if not legs:
            raise Refusal("burst needs at least one --leg")
        if "visual" in legs and not args.visual_branch:
            raise Refusal("the visual leg needs --visual-branch M or B (the ROW 2 branch)")
        root = str(dispatch_url).rstrip("/")
        root = root[: -len("/v1")] if root.endswith("/v1") else root
        widths = {
            leg: resolve_width(
                _alias_of(leg), args.width, args.width_reason, fetch=fetch, dispatch_url=root
            )
            for leg in legs
        }
        header["width"] = {leg: w.as_dict() for leg, w in widths.items()}
        texts = synthetic_texts(N_RULED_TEXTS)
        header["inputs"] = {
            "texts_n": len(texts),
            "texts_sha256": hashlib.sha256("\n".join(texts).encode()).hexdigest(),
        }
        if "visual" in legs:
            all_crops = [Path(p) for p in sorted(glob.glob(args.crops_glob))]
            vis_paths = select_crops(all_crops)
            header["inputs"]["crops"] = [file_record(p, dims_reader=dims_reader) for p in vis_paths]
        header["legs"] = legs
        header["visual_branch"] = args.visual_branch
        header["seconds"] = args.seconds
        header["once"] = bool(args.once)
        aliases = sorted({_alias_of(leg) for leg in legs})

    print(json.dumps(header, indent=1, default=str), flush=True)
    if args.dry_run:
        print(
            f"DRY RUN — no plane call. database={database} width={json.dumps(header['width'])} "
            f"mode={args.mode}",
            flush=True,
        )
        if args.mode == "probe-visual":
            print("candidate order: " + ", ".join(header["candidate_order"]), flush=True)
        return 0

    out.mkdir(parents=True, exist_ok=True)
    id_start = {} if args.no_identity else {a: identity(a) for a in aliases}
    (out / "identity-start.json").write_text(json.dumps(id_start, indent=1, default=str) + "\n")
    for a, rec in id_start.items():
        print(f"IDENTITY START {a}: {json.dumps(rec, sort_keys=True, default=str)}", flush=True)

    from km.common.llm import EMBED_SENTINEL, LLMClient

    make_client = seams.make_client or (lambda: LLMClient(cfg, purpose=PURPOSE))
    client = make_client()
    assert_dispatched(client)
    recorder = ShapeRecorder(EMBED_SENTINEL)
    inner = getattr(client, "_client", None)
    if isinstance(inner, httpx.Client):
        recorder.attach(inner)

    rc = 0
    report: dict[str, Any] = {"header": header}
    if args.mode == "probe-visual":
        if over is None:
            raise Refusal("no over-window crop selected")
        uris = [_data_uri(p) for p in crops]
        over_uri = _data_uri(over)
        url = f"{client._gateway_root}/vllm/embeddings"

        def post(body: dict) -> tuple[int, list[list[float]] | None]:
            try:
                resp = client._post(url, body, read_timeout_s=args.read_timeout_s)
            except httpx.HTTPStatusError as exc:
                return exc.response.status_code, None
            data = sorted(resp.json()["data"], key=lambda d: d["index"])
            return 200, [d["embedding"] for d in data]

        def single(i: int) -> list[float]:
            return client.embed_visual_image(
                crops[i], dimensions=dim, read_timeout_s=args.read_timeout_s
            )

        res = probe_visual(uris, over_uri, post=post, single=single, dimensions=dim)
        res["singles_via"] = "LLMClient.embed_visual_image (production path)"
        res["candidates_via"] = f"LLMClient._post -> {client._gateway_root}/vllm/embeddings"
        report["probe_visual"] = res
        print(
            f"PROBE-VISUAL accepted={res['accepted']} over_window_status="
            f"{res['over_window']['status']}",
            flush=True,
        )
    else:
        stop = threading.Event()
        gauge = InFlight()
        calls_lock = threading.Lock()
        calls_fh = (out / "calls.jsonl").open("a", encoding="utf-8")
        samples_fh = (out / "samples-dispatch.jsonl").open("a", encoding="utf-8")

        def log_call(row: dict) -> None:
            with calls_lock:
                calls_fh.write(json.dumps(row) + "\n")
                calls_fh.flush()

        texts = synthetic_texts(N_RULED_TEXTS)
        rt = args.read_timeout_s
        legs_fn: dict[str, Callable[[], Any]] = {
            "text-ruled": lambda: client.embed_texts(
                texts, model=TEXT_ALIAS, read_timeout_s=rt, extra_body={"cache": dict(CACHE_KEY)}
            ),
            "text-single": lambda: client.embed_texts(
                texts[:1],
                model=TEXT_ALIAS,
                read_timeout_s=rt,
                extra_body={"cache": dict(CACHE_KEY)},
            ),
        }
        if "visual" in header["legs"]:
            if args.visual_branch == "M" and getattr(client, "embed_visual_images", None) is None:
                raise Refusal(
                    "branch M needs LLMClient.embed_visual_images (plan EMBEDCAP ROW 2, lane ec-a)"
                )
            legs_fn["visual"] = lambda: visual_leg(
                client, args.visual_branch, vis_paths, dimensions=dim
            )
        root = str(dispatch_url).rstrip("/")
        root = root[: -len("/v1")] if root.endswith("/v1") else root
        done = threading.Event()

        def sampler() -> None:
            while not done.is_set():
                row = {
                    "ts": _utc(),
                    "driver_in_flight": gauge.read(),
                    "dispatch": _engine_view(fetch(root), aliases),
                }
                samples_fh.write(json.dumps(row) + "\n")
                samples_fh.flush()
                print(f"SAMPLE {json.dumps(row, sort_keys=True)}", flush=True)
                done.wait(args.sample_seconds)

        st = threading.Thread(target=sampler, daemon=True)
        st.start()
        results: dict[str, dict] = {}

        def run_leg(leg: str) -> None:
            results[leg] = run_burst(
                leg,
                legs_fn[leg],
                width=widths[leg].k,
                seconds=args.seconds,
                once=args.once,
                log_call=log_call,
                stop=stop,
                gauge=gauge,
            )

        threads = [threading.Thread(target=run_leg, args=(leg,)) for leg in header["legs"]]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        done.set()
        st.join(timeout=5)
        calls_fh.close()
        samples_fh.close()
        report["legs"] = results
        if stop.is_set():
            rc = 1
            print("STOPPED: a call failed (stop rule) — see calls.jsonl", flush=True)

    report["request_shapes"] = recorder.snapshot()
    id_end = {} if args.no_identity else {a: identity(a) for a in aliases}
    (out / "identity-end.json").write_text(json.dumps(id_end, indent=1, default=str) + "\n")
    verdicts = {a: compare_identity(id_start.get(a), id_end.get(a)) for a in aliases}
    for a, rec in id_end.items():
        print(f"IDENTITY END {a}: {json.dumps(rec, sort_keys=True, default=str)}", flush=True)
        print(f"SERVE GUARD {a}: {json.dumps(verdicts[a], sort_keys=True)}", flush=True)
    report["serve_guard"] = verdicts
    report["identity_skipped"] = bool(args.no_identity)
    if any(v["verdict"] == "VOID" for v in verdicts.values()):
        rc = rc or RC_VOID
        print("VOID: a serve-identity void key moved during the run", flush=True)
    elif not args.no_identity and any(v["verdict"] == "UNREAD" for v in verdicts.values()):
        # A guard that could not read is not a pass (it cannot see a serve change).
        rc = rc or RC_IDENTITY_UNREAD
        print(
            "UNREAD: the serve guard could not read a void key — no serve-change evidence",
            flush=True,
        )
    report["ended_utc"] = _utc()
    report["rc"] = rc
    write_report(out / "report.json", report)
    print(f"report: {out / 'report.json'} rc={rc}", flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
