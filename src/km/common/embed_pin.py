"""The embed-sentinel PIN as a document: its serve identity, the reference-miss classification,
archiving and the atomic write (OI-519, session 112 lane EP).

Owner instruction (session 112): "a version change with vLLM ... will likely happen from
time-to-time so the system needs to have a method of accomodating it. Between serving
configuration changes, the fingerprint should remain identical."

What this module adds to the OI-116 pin (``src/km/common/data/embed_sentinel_<alias>.json``):

* ``serve_identity`` — the owner's STATEMENT (R-147-264), in :func:`km.common.serving.engine_serve_identity`'s shape
  (the old ``served_model_fingerprint`` key is the gateway's ``/v1/models`` stub and identifies
  nothing — probe p02; it is kept on old pins and marked legacy on new ones).
* a CLASSIFICATION of a C2b (``sentinel_reference``) miss, added by the CALLER — the pure
  ``km.common.llm._check_embed_response`` is untouched. Three readings, none of them a pass:
  the serve identity CHANGED since the pin (name the fields), NO READABLE identity field moved
  (unreadable serving config may still have — probe p04: two serves equal on every read field
  sit at cos 0.999011), or the pin carries no identity (a legacy pin).

⚠ C2b is a SLOT-CORRUPTION instrument, not a serving-parity one: 0.999011 clears its 0.999 bar,
so a green canary after a re-pin says nothing about parity between two serves.

Pure except :func:`load_pin_doc` / :func:`archive_pin` / :func:`write_pin_atomic` (local files).
No network, no DB.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from km.common.serving import compare_serve_identity

#: The pin key the ENGINE-read identity lives under.
SERVE_IDENTITY_KEY = "serve_identity"
#: The pre-session-112 key: the gateway's /v1/models stub. Kept, never read for identity.
#: (PURE — no plane call; it joins the OI-390 driver-audit union through this TEXT and is
#: classified N there, eval/tools/oi390_driver_audit.py.)
LEGACY_FINGERPRINT_KEY = "served_model_fingerprint"
LEGACY_FINGERPRINT_NOTE = (
    "LEGACY: the LiteLLM gateway /v1/models stub (created 1677610602, owned_by openai) — "
    "identifies nothing; the identity is serve_identity (OI-519)"
)
#: The pin key an audited re-pin / stamp writes its own summary under (read by `km status`).
REPIN_KEY = "repin"

#: The classification verdicts of a C2b miss (closed; pinned by a test).
VERDICT_CHANGED = "serve_changed"
VERDICT_NO_READABLE_CHANGE = "no_readable_change"
VERDICT_LEGACY = "legacy_pin"
VERDICT_LIVE_UNREAD = "live_unread"
VERDICTS = (VERDICT_CHANGED, VERDICT_NO_READABLE_CHANGE, VERDICT_LEGACY, VERDICT_LIVE_UNREAD)

#: The C2b check name in ``_check_embed_response``'s failure descriptors.
REFERENCE_CHECK = "sentinel_reference"


def load_pin_doc(path: Path) -> dict[str, Any] | None:
    """The pin JSON (vector included) or None when absent/unreadable. Never raises."""
    try:
        if not path.exists():
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def pin_identity(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    """The pin's ENGINE-read serve identity, or None (absent = a legacy pin)."""
    ident = (doc or {}).get(SERVE_IDENTITY_KEY)
    return ident if isinstance(ident, dict) and ident else None  # `{}` = absent (legacy)


def identity_unreadable(ident: dict[str, Any] | None) -> bool:
    """True when a live record compares NOTHING: None, or every compared field unread (a gateway
    route exists but the engine reads all failed). Such a record is never pinned (Fable branch r2
    MINOR 1) — it would attribute the pin's own blindness to the live side on every later miss."""
    from km.common.serving import SERVE_IDENTITY_COMPARED_FIELDS

    if not ident:
        return True
    return all(ident.get(f) is None for f in SERVE_IDENTITY_COMPARED_FIELDS)


def file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def classify_reference_miss(
    pinned: dict[str, Any] | None, live: dict[str, Any] | None
) -> dict[str, Any]:
    """Classify a C2b failure against the serve identities. STILL a failure in every branch.

    Returns ``{"verdict", "changed", "unread_fields"}`` (``changed`` = ``{field: [pinned,
    live]}``). The ``changed`` verdict needs at least one field READ on both sides that
    differs; a field unread on either side is never evidence of change (known-worse test).
    """
    if pinned is None:
        return {"verdict": VERDICT_LEGACY, "changed": {}, "unread_fields": []}
    from km.common.serving import SERVE_IDENTITY_COMPARED_FIELDS

    if live is None:
        return {
            "verdict": VERDICT_LIVE_UNREAD,
            "changed": {},
            "unread_fields": list(SERVE_IDENTITY_COMPARED_FIELDS),
        }
    changed, unread = compare_serve_identity(pinned, live)
    if not changed and len(unread) == len(SERVE_IDENTITY_COMPARED_FIELDS):
        # A gateway route exists but nothing was comparable: that is an UNREAD live identity,
        # never "no readable change" (Fable branch r1 MINOR 2).
        return {"verdict": VERDICT_LIVE_UNREAD, "changed": {}, "unread_fields": unread}
    verdict = VERDICT_CHANGED if changed else VERDICT_NO_READABLE_CHANGE
    return {"verdict": verdict, "changed": changed, "unread_fields": unread}


def failure_detail(classification: dict[str, Any]) -> dict[str, Any]:
    """The ``km.embed_probe.detail`` keys a classified C2b failure carries.

    ``serve_changed`` (the plan's key) is present ONLY on the changed verdict; every branch
    carries ``serve_identity_check`` with the verdict, so a reader never infers "unchanged"
    from an absent key.
    """
    out: dict[str, Any] = {"serve_identity_check": dict(classification)}
    if classification["verdict"] == VERDICT_CHANGED:
        out["serve_changed"] = classification["changed"]
    return out


def pass_detail(pinned: dict[str, Any] | None, live: dict[str, Any] | None) -> dict[str, Any]:
    """On a PASSING probe: ``serve_identity_stale`` when a READ field moved (Fable r2 fold 4).

    The pin is still good (C2b passed) but its recorded identity no longer describes the
    serve, so the next miss would be misclassified — ``km embed-probe --stamp-identity``
    re-stamps it and keeps the vector. Empty dict when nothing moved or nothing was read.
    """
    if pinned is None or live is None:
        return {}
    changed, _ = compare_serve_identity(pinned, live)
    # NIT 8 (Fable branch r1): a field UNREAD in the pin that is readable NOW is stale too — the
    # stamp would record a fuller identity. PASS side only; the miss classifier never does this.
    from km.common.serving import SERVE_IDENTITY_COMPARED_FIELDS

    for f in SERVE_IDENTITY_COMPARED_FIELDS:
        if pinned.get(f) is None and live.get(f) is not None:
            changed[f] = [None, live.get(f)]
    return {"serve_identity_stale": changed} if changed else {}


def reference_miss_message(model: str, detail: dict[str, Any]) -> str | None:
    """The operator text for a classified C2b miss (canary line, km health, CLI stderr)."""
    check = (detail or {}).get("serve_identity_check")
    if not isinstance(check, dict):
        return None
    dim = (detail or {}).get("dimension_changed")
    if dim:
        # post-ING-1 (D) / D-51 D-1: a dimension move is a WEIGHTS move — STOP + one owner line, never a re-pin
        return (
            f"{model}: STOP-OWNER — the embedding dimension moved {dim[0]} -> {dim[1]} since the pin (a weights move): "
            "ask the owner; a re-pin does not repair stored vectors (re-embed question). Never `--repin`."
        )
    verdict = check.get("verdict")
    unread = check.get("unread_fields") or []
    tail = f" (unread: {', '.join(unread)})" if unread else ""
    if verdict == VERDICT_CHANGED:
        fields = ", ".join(sorted((check.get("changed") or {}).keys()))
        # Post-ING-1 (D), owner R-142-103 (2): the serve-identity guards carry the re-pin step. REPIN-DUE names the
        # DECISION tool, never the bare --repin (REREVIEW m8): the decision needs the pre-act cos and the floor.
        return (
            f"{model}: serve config changed since pin ({fields}){tail} — REPIN-DUE: run "
            "`scripts/s142/embed_pin_decide.py` (pre-act read, cos vs the old pin, the floor); it prints the audited "
            "`--repin --min-cos-vs-old <floor>` act or the owner line (still a FAILURE; never a lowered bar)"
        )
    if verdict == VERDICT_NO_READABLE_CHANGE:
        return (
            f"{model}: no READABLE identity field moved{tail} — unreadable serving config may "
            "still have (a real serving fault is not excluded)"
        )
    if verdict == VERDICT_LEGACY:
        return f"{model}: identity unknown (legacy pin)"
    if verdict == VERDICT_LIVE_UNREAD:
        return f"{model}: live serve identity UNREAD — no classification"
    return None


def stale_message(model: str, stale: dict[str, Any]) -> str:
    fields = ", ".join(sorted(stale.keys()))
    return (
        f"{model}: pin passes but its serve_identity is stale ({fields}) — "
        f'`km embed-probe --stamp-identity --reason "<why>"`'
    )


def archive_name(model: str, when: datetime) -> str:
    """``embed_sentinel_<alias>.<YYYYmmddTHHMMSSZ>.json`` — never the loader's exact name."""
    stamp = when.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"embed_sentinel_{model}.{stamp}.json"


def archive_pin(path: Path, model: str, when: datetime) -> Path:
    """Copy the current pin aside (metadata kept); refuse to clobber an existing archive."""
    dest = path.parent / archive_name(model, when)
    if dest.exists():
        raise FileExistsError(f"archive already exists: {dest}")
    shutil.copy2(path, dest)
    return dest


def write_pin_atomic(path: Path, doc: dict[str, Any]) -> str:
    """Write ``doc`` to ``path`` via a temp file + ``os.replace``; return the new sha256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(doc, ensure_ascii=False).encode("utf-8")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(body)
    os.replace(tmp, path)
    return hashlib.sha256(body).hexdigest()


# ---------------------------------------------------------------------------------------------
# The C2b bar and the shared re-pin guards. There is NO background auto re-pin: R-142-166 retired
# R-122-3's auto path (and the retry of in-flight requests); a pin is re-captured only at the
# points of use (``km embed-probe --repin``, scripts/s142/embed_pin_decide.py). PURE: no file,
# no network, no DB.
# ---------------------------------------------------------------------------------------------

#: The C2b bar — mirrors ``km.common.llm._check_embed_response``'s ``sentinel_cos_min`` default
#: (a test pins the two equal, so this copy can never drift silently).
C2B_COS_MIN = 0.999
#: The identity field that names the weights quantization. It is in
#: ``serving.SERVE_IDENTITY_UNREADABLE_RESIDUAL`` today, so a live record does not carry it;
#: the version-move rule allows it unread and records that.
QUANTIZATION_FIELD = "quantization"


def _root_guard(p: dict[str, Any], live: dict[str, Any]) -> str | None:
    """The weights root READ on both sides and EQUAL — used by the version-move decision rule."""
    if p.get("root") is None or live.get("root") is None:
        return "weights_root_unread"
    if p["root"] != live["root"]:
        return "weights_root_changed"
    return None


def _quantization_guard(p: dict[str, Any], live: dict[str, Any]) -> str | None:
    pq, lq = p.get(QUANTIZATION_FIELD), live.get(QUANTIZATION_FIELD)
    if pq is None or lq is None:
        return "quantization_unread"
    if pq != lq:
        return "quantization_changed"
    return None


def _dimension_guard(pinned_dim: int | None, live_dim: int | None) -> str | None:
    if pinned_dim is None or live_dim is None:
        return "dimension_unread"
    if pinned_dim != live_dim:
        return "dimension_changed"
    return None


# ---------------------------------------------------------------------------------------------
# Post-ING-1 (D), owner R-142-103: the re-pin on an OBSERVED version move (the ONE rule). PURE. Called by scripts/s142/embed_pin_decide.py.
# ---------------------------------------------------------------------------------------------

#: The interim drift floor for an ask-free version-move re-pin, as ruled by R-142-166 (the owner's
#: answer to the F question; not measured): the cos of the ONE re-pin he ordered on observed evidence (R-142-103 (1), audit 514644, the visual
#: pin on the shared gpu-host:8003 engine). A move at or above it re-pins with no ask; below it is an owner line.
#: NOT a bound on a same-root weights-precision change it cannot see (quantization/dtype are unreadable today,
#: serving.SERVE_IDENTITY_UNREADABLE_RESIDUAL; p04 recorded two serves equal on every read field at cos 0.999011).
INTERIM_VERSION_MOVE_FLOOR = 0.998827
UNCHANGED = "UNCHANGED"
REPIN = "REPIN"
STOP_OWNER = "STOP-OWNER"
UNREAD = "UNREAD"
VERSION_MOVE_ACTIONS = (UNCHANGED, REPIN, STOP_OWNER, UNREAD)


def version_move_repin_decision(
    *,
    pinned: dict[str, Any] | None,
    live: dict[str, Any] | None,
    pinned_dim: int | None,
    live_dim: int | None,
    cos_vs_old_pin: float | None,
    floor: float,
) -> dict[str, Any]:
    """Does an OBSERVED serve move re-pin with no ask (R-142-103 (2))? ``{"action", "reason", "record"}``.

    Guards: (i) no ``cos < C2B_COS_MIN`` precondition (R-142-103 re-captures a still-passing pin on a version
    move); (ii) quantization READ-and-different =
    STOP-OWNER, UNREAD = allowed and recorded (``record["quantization_read"] is False``; the visual re-pin the owner
    ordered at audit 514644 was made with it unread). Added, stricter: max_model_len moved = STOP-OWNER. Weights root, dimension guards
    as in the shared helpers. Controller decision D-51 D-1: a WEIGHTS move (root, max_model_len, dimension) or a read
    quantization move is STOP + one owner line (stored vectors came from other weights; a re-pin does not repair
    them), never an automatic re-pin.

    UNCHANGED: no readable field moved and the vectors did not move (cos >= C2B_COS_MIN or unread). A NO-READABLE-
    CHANGE whose cos is READ and below C2B_COS_MIN is STOP-OWNER "vectors moved with no readable change" (REREVIEW m2:
    a reference miss, never "nothing to do"). A LEGACY pin or an UNREAD live identity is UNREAD (STOP).
    ``floor``: (0, 1] (a still-passing pin is in scope here, unlike a C2b-miss-only rule); outside = ValueError."""
    if (
        isinstance(floor, bool)
        or not isinstance(floor, int | float)
        or not math.isfinite(floor)
        or not 0.0 < float(floor) <= 1.0
    ):
        raise ValueError(f"version-move re-pin floor {floor!r} must be a number in (0, 1]")
    cos = (
        cos_vs_old_pin
        if isinstance(cos_vs_old_pin, int | float) and math.isfinite(cos_vs_old_pin)
        else None
    )
    record: dict[str, Any] = {
        "cos_vs_old_pin": cos,
        "floor": float(floor),
        "pinned_dim": pinned_dim,
        "live_dim": live_dim,
        "quantization_read": bool(
            pinned
            and live
            and pinned.get(QUANTIZATION_FIELD) is not None
            and live.get(QUANTIZATION_FIELD) is not None
        ),
    }

    def out(action: str, reason: str, **extra: Any) -> dict[str, Any]:
        return {"action": action, "reason": reason, "record": {**record, **extra}}

    cls = classify_reference_miss(pinned if pinned else None, live if live else None)
    record["verdict"] = cls["verdict"]
    if cls["verdict"] in (VERDICT_LEGACY, VERDICT_LIVE_UNREAD):
        return out(UNREAD, cls["verdict"], unread_fields=cls["unread_fields"])
    if cls["verdict"] == VERDICT_NO_READABLE_CHANGE:
        if cos is not None and cos < C2B_COS_MIN:
            return out(STOP_OWNER, "vectors_moved_no_readable_change")
        return out(UNCHANGED, "no_readable_change")
    assert pinned is not None and live is not None  # the changed verdict reads both sides
    changed = cls["changed"]
    record["changed"] = changed
    why = _root_guard(pinned, live)
    if why:
        return out(UNREAD if why.endswith("_unread") else STOP_OWNER, why)
    if pinned.get("max_model_len") is None or live.get("max_model_len") is None:
        return out(UNREAD, "max_model_len_unread")
    if pinned["max_model_len"] != live["max_model_len"]:
        return out(STOP_OWNER, "max_model_len_changed")
    if _quantization_guard(pinned, live) == "quantization_changed":
        return out(STOP_OWNER, "quantization_changed")
    why = _dimension_guard(pinned_dim, live_dim)
    if why:
        return out(UNREAD if why.endswith("_unread") else STOP_OWNER, why)
    if cos is None:
        return out(UNREAD, "cos_vs_old_pin_unread")
    if cos < floor:
        return out(STOP_OWNER, "cos_below_floor")
    return out(
        REPIN,
        "version_move_same_weights",
        quantization_unread=not record["quantization_read"],
    )


def identity_summary(ident: dict[str, Any] | None) -> dict[str, Any] | None:
    """The compared fields only — what an audit row / status line quotes."""
    if ident is None:
        return None
    from km.common.serving import SERVE_IDENTITY_COMPARED_FIELDS

    return {f: ident.get(f) for f in SERVE_IDENTITY_COMPARED_FIELDS}
