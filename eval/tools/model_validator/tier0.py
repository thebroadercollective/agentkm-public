"""E6 validator — Tier 0 serving sanity (design §2.2, Task 1).

Cheap, mostly DISQUALIFYING checks that decide whether a candidate serve is measurable at all:
the alias answers on its own family, the dispatcher sees ONE set of weights under free
placement, the window really is 65535 (the "not 65536" class), constrained decoding works
through the production extraction path, the temperature flag was applied (advisory — the
record is the owner's attestation, OI-68), a solo throughput smoke reading, and that the embed
families were not displaced by the swap.

Tier 0 runs BEFORE ``arm-register`` (F6): it is what decides whether registering is sane, so
it neither calls `load_arm` nor writes a file the exit-6 glob looks at, and ``tier0.json``
carries no arm stamp.
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from extract_engines import extract_alias_csv
from zh_probe_pack import probe_chat_family, probe_embed_family, probe_rerank_family

from km.common.llm import thinking_kwargs
from km.common.serving import (
    MODELS_PATH,
    GatewayRoute,
    gateway_alias_routes,
    http_get_json,
)
from model_validator import arms as arms_mod
from model_validator.common import (
    CONFIG_SOURCE,
    DEFAULT_WINDOW,
    LOAD_NOTE,
    NO_CACHE,
    W2_RETRIEVAL,
    WINDOWS,
    RunPaths,
    dispatch_snapshot,
    engine_identity,
    extract_batch,
    homogeneous_weights,
    make_chunk,
    placement,
    served_extract_engines,
    sha256_file,
    utc_now,
    write_json,
)

__all__ = [
    "Check",
    "check_config_overlay",
    "engine_versions",
    "gateway_routes",
    "run_tier0",
    "w2_alias_family",
]

#: How long a single `/version` or `/v1/models` read may take. These are static handlers on an
#: engine that is already answering tier 0's chat probes; a slow one is a gap to RECORD, not a
#: reason to hold the arm up.
VERSION_TIMEOUT_S = 5.0

#: The two ingestion embed aliases an extraction swap must not displace (design §2.2).
EMBED_ALIASES = {"km-embed-text-ingestion": None, "km-embed-visual-ingestion": 1024}

#: A filler unit for the window calibration. One short ASCII word per unit keeps the
#: tokens-per-unit ratio close to 1 and stable across tokenizers.
_FILLER_UNIT = " word"

#: High-entropy prompt for the temperature-pin check — a pinned temperature 0 serve returns
#: the same continuation every time; an unpinned one wanders.
_TEMP_PROMPT = "Continue this list with ten unusual words, comma-separated: xylophone, quasar,"

#: Corrections the window calibration may spend after the two-point slope estimate. Each is one
#: cheap ``max_tokens=1`` call; the bound is what keeps a pathological tokenizer from looping.
_MAX_CALIBRATION_STEPS = 6


@dataclass
class Check:
    """One tier-0 reading.

    ``passed`` is ``bool | None``: **None is WITHHELD** — the check did not measure anything,
    which is neither a pass nor a failure (OI-386's class: a PASS printed for a bar nothing was
    read against is worse than no line at all). Only ``passed is False`` disqualifies; a
    withheld check is written with ``disqualifying=False`` and says why in ``note``.
    """

    name: str
    passed: bool | None
    disqualifying: bool
    detail: dict = field(default_factory=dict)
    note: str = ""

    def to_json(self) -> dict:
        return {
            "name": self.name,
            "passed": self.passed,
            "disqualifying": self.disqualifying,
            "detail": self.detail,
            "note": self.note,
        }


#: m3: what TIER 0 sends per route (OI-57) — written here rather than quoted from
#: `zh_probe_pack.CACHE_POSTURE`, whose /chat/completions text names THAT runner's call sites
#: (P-EXTRACT, P-GENERATE, ocr_page) and is simply false about this one.
_CACHE_POSTURE = {
    "/chat/completions": (
        "cache:{no-cache} on every call — via extra_body for the family probe, the window "
        "calibration and the throughput smoke (LLMClient._chat merges extra_body into the body, "
        "llm.py:868-900); via _extract_extra_body inside the production extraction path for the "
        "constrained-decoding check; written straight into the raw body by "
        "_raw_chat_no_temperature for the temperature-pin check"
    ),
    "/embeddings": (
        "cache:{no-cache} set unconditionally by the client itself (LLMClient._post_embeddings, "
        "llm.py:1053) — the embed check passes no extra_body and needs none"
    ),
}


def cache_posture() -> dict:
    """What THIS tier actually sends per route (OI-57)."""
    return dict(_CACHE_POSTURE)


def _fallback_engine(get_engine: Any) -> Any:
    """The no-``dsn`` engine: KM_DATABASE_URL from the PROCESS env only (OI-570). Unset / empty / unparseable raises
    ``DsnRefused`` — which ``check_config_overlay`` records as a SKIP, never a silent read of production km through
    the /etc/km/env fallback. An exported km (the E6 runline, scripts/e6/env.sh) is allowed."""
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    return get_engine("worker")


def check_config_overlay(dsn: str | None = None) -> Check:
    """ADVISORY (m2): does the DB carry ``extraction.*`` rows this run did not see?

    The validator builds its config with `load_config` — ``km.toml`` ONLY — while the workers
    it is standing in for run under `effective_config` (cli/main.py:3095), which overlays the
    ``km.config`` table on top of the toml. Once a key is seeded there, editing ``km.toml``
    does nothing, so a non-empty ``extraction.*`` overlay means this tier measured a request
    shape production does not use. Advisory, not disqualifying: the overlay may be identical to
    the toml, and reading the DB is not this tier's job. Skips gracefully when there is no
    reachable database.

    `m5`: passing a ``dsn`` used to SKIP. The branch built an engine only when ``dsn is None``
    and raised ``"no engine"`` otherwise, so the one way to point this check at a specific
    database was also the one way to guarantee it checked nothing — and it reported that as a
    pass. A DSN now builds an engine FOR that DSN, through the same
    `km.common.db._to_sqlalchemy_url` normalisation every other reader uses.
    """
    detail: dict[str, Any] = {"config_source": CONFIG_SOURCE}
    try:
        from sqlalchemy import create_engine
        from sqlalchemy import text as sql_text

        from km.common.db import _to_sqlalchemy_url, get_engine

        engine = (
            _fallback_engine(get_engine)
            if dsn is None
            else create_engine(_to_sqlalchemy_url(dsn), future=True)
        )
        with engine.connect() as conn:
            # Bounded read (OI-201): an equality-shaped count over the tiny `config` table
            # under an explicit statement timeout. No corpus table is touched.
            conn.execute(sql_text("SET LOCAL statement_timeout = '5s'"))
            n = conn.execute(
                sql_text("SELECT count(*) FROM km.config WHERE key LIKE 'extraction.%'")
            ).scalar_one()
    except Exception as exc:  # noqa: BLE001 — no DB is a SKIP, never a tier-0 failure
        detail["skipped"] = f"{type(exc).__name__}: {exc}"
        return Check(
            name="config_overlay",
            passed=True,
            disqualifying=False,
            detail=detail,
            note="ADVISORY — skipped: no reachable km.config to compare against",
        )
    detail["extraction_overlay_rows"] = int(n)
    detail["dsn_database"] = None if dsn is None else dsn.rsplit("/", 1)[-1].split("?")[0]
    return Check(
        name="config_overlay",
        passed=int(n) == 0,
        disqualifying=False,
        detail=detail,
        note=(
            "ADVISORY — km.config carries extraction.* rows that effective_config overlays for "
            "the workers and load_config does NOT apply here; diff them before reading this "
            "tier's request_shape as production's"
        ),
    )


# ------------------------------------------------------------------------------ checks


def check_alias_resolves(client: Any, alias: str) -> Check:
    """The alias answers on ITS OWN family — a chat alias on /chat/completions."""
    try:
        probe_chat_family(client, alias)
    except Exception as exc:  # noqa: BLE001 — a dead alias is a RESULT, not a crash
        return Check(
            name=f"alias_resolves:{alias}",
            passed=False,
            disqualifying=True,
            detail={"alias": alias, "error": f"{type(exc).__name__}: {exc}"},
            note="probe by FAMILY: an embed alias is probed on /embeddings, never here",
        )
    return Check(
        name=f"alias_resolves:{alias}",
        passed=True,
        disqualifying=True,
        detail={"alias": alias},
    )


def check_identity(identity: dict, placement_value: str | None, aliases: list[str]) -> Check:
    """One set of weights across the served extract engines, under FREE placement.

    OI-244: `km status` does not render engine identity, so the run log is the only place a
    reader can later check WHICH weights produced these numbers.
    """
    served = served_extract_engines(identity, aliases)
    ok, why = homogeneous_weights(identity, aliases)
    free = placement_value == "free"
    detail = {
        "engine_identity": identity,
        "served": served,
        "placement": placement_value,
        "homogeneous": ok,
    }
    if not ok:
        detail["why"] = why
    return Check(
        name="identity",
        passed=bool(ok and free),
        disqualifying=True,
        detail=detail,
        note=(
            "affinity placement changes how documents are split between engines, so an arm "
            "measured under it is not comparable with one measured under free placement"
        ),
    )


def _probe_extra_body(extra_body: Mapping[str, Any] | None) -> dict:
    """The ``extra_body`` a tier-0 probe sends — the OI-57 cache buster, or the caller's own.

    ONE object per check, built by the caller and passed to every call inside it (round-1
    MINOR-3): the window calibration's two-point slope, its bidirectional walk, its landing call
    and its overflow leg must all render the SAME prompt framing, or the constant offset an
    ``enable_thinking`` render adds moves mid-walk and the calibration never lands. ``None`` —
    every window-1 call site — is `dict(NO_CACHE)`, byte for byte the body w1 always sent.
    """
    return dict(NO_CACHE) if extra_body is None else dict(extra_body)


def _prompt_tokens(
    client: Any, alias: str, units: int, *, extra_body: Mapping[str, Any] | None = None
) -> int | None:
    """``usage.prompt_tokens`` for a maximally cheap request carrying ``units`` filler units.

    M1 — this calls ``_chat``, NEVER ``generate``. ``generate``/``generate_verbose`` carry
    D-IMPL-13's empty-``length`` defense (llm.py:1533-1553): a serve that spends its budget on
    ``reasoning_content`` comes back at ``max_tokens=1`` with ``finish_reason="length"`` and
    empty ``content``, so those wrappers RETRY at ``max_tokens=2`` and then raise
    ``LLMEmptyAnswer``. Both outcomes are catastrophic misreadings here — the retry at a
    ~65534-token prompt is itself the 400 this check is trying to provoke deliberately, and the
    raise would DISQUALIFY a thinking-mode candidate whose window is in fact correct. ``_chat``
    makes exactly ONE request and sets ``last_usage`` from the response whatever the content is
    (llm.py:906-907), which is all a token calibration needs.
    """
    client._chat(
        [{"role": "user", "content": "count:" + _FILLER_UNIT * units}],
        model=alias,
        max_tokens=1,
        temperature=0.0,
        # The CALLER's body (MINOR-3): window 2 adds the explicit `enable_thinking: false`
        # (OI-407) to the cache buster and passes the SAME object to every call of this walk;
        # window 1 passes nothing and the request is byte for byte the one w1 always sent. The
        # census (`test_thinking_default_pin`) cannot see through a variable, so the window-2
        # body is pinned by `test_the_w2_window_calibration_states_enable_thinking` instead.
        extra_body=_probe_extra_body(extra_body),
    )
    usage = getattr(client, "last_usage", None)
    if isinstance(usage, dict) and isinstance(usage.get("prompt_tokens"), int):
        return int(usage["prompt_tokens"])
    return None


def check_window(
    client: Any,
    alias: str,
    identity: dict,
    *,
    window: int,
    extra_body: Mapping[str, Any] | None = None,
    absent_note: str | None = None,
) -> Check:
    """(a) the engine REPORTS the window, (b) a request that fills it is accepted.

    (b) is calibrated with ``usage.prompt_tokens`` rather than an offline tokenizer: the only
    tokenizer this repo carries is BGE-M3's (config.py:494-522), which is not the candidate's
    vocabulary, so counting locally would measure the wrong model. Two probe calls give the
    tokens-per-filler-unit slope, then a bounded walk lands on ``window - 1``; the landing call
    itself (``max_tokens = 1``) is the window-sized request. One more filler unit must then be
    REJECTED — advisory only, because a gateway may map the overflow to some other 4xx.

    M2 — the PASS is strict: ``observed == target``. A calibration that stopped three tokens
    short proves only that a 65531-token prompt is accepted, which every 32K serve also does;
    reporting that as "the window is 65535" is the exact silent-degradation class this tier
    exists to catch. Non-convergence and a vanished ``usage`` are both FAILURES that say so by
    name, and the overflow leg is skipped (``"not_run"``) rather than run from a prompt that
    was never at the boundary.
    """
    served = identity.get(alias)
    if not isinstance(served, dict):
        # m10: the alias is not in the dispatcher's identity map at all. That is not "the
        # window is wrong", it is "there is nothing to ask" — say which.
        return Check(
            name="window",
            passed=False,
            disqualifying=True,
            detail={"alias": alias, "expected_window": window, "max_model_len": None},
            note=(
                absent_note
                if absent_note is not None
                else (
                    f"{alias} is not in the dispatcher's engine identity (engine down?) — bring "
                    "the engine up, or restart km-dispatch job-idle so the fingerprint is "
                    "re-baselined"
                )
            ),
        )
    reported = served.get("max_model_len")
    detail: dict[str, Any] = {"alias": alias, "expected_window": window, "max_model_len": reported}
    if reported != window:
        return Check(
            name="window",
            passed=False,
            disqualifying=True,
            detail=detail,
            note="the served max_model_len is not the pinned window (the 65535-not-65536 class)",
        )

    target = window - 1
    try:
        n0, n1 = 256, 4096
        probe_body = _probe_extra_body(extra_body)
        t0 = _prompt_tokens(client, alias, n0, extra_body=probe_body)
        t1 = _prompt_tokens(client, alias, n1, extra_body=probe_body)
        if t0 is None or t1 is None:
            detail["error"] = "the gateway returned no usage.prompt_tokens on a probe call"
            detail["overflow_rejected"] = "not_run"
            return Check(
                name="window",
                passed=False,
                disqualifying=True,
                detail=detail,
                note="without usage the window cannot be calibrated against the served model",
            )
        slope = max((t1 - t0) / float(n1 - n0), 1e-6)
        units = max(int(n1 + (target - t1) / slope), 0)
        observed = _prompt_tokens(client, alias, units, extra_body=probe_body)
        calls = 3
        # A bidirectional walk: the step is signed, so an overshoot is corrected the same way
        # an undershoot is. The old loop broke out of an overshoot after ONE step back, which
        # is why it could return without ever reaching the target.
        for _ in range(_MAX_CALIBRATION_STEPS):
            if observed is None or observed == target:
                break
            step = int(round((target - observed) / slope))
            if step == 0:
                step = 1 if observed < target else -1
            units = max(units + step, 0)
            observed = _prompt_tokens(client, alias, units, extra_body=probe_body)
            calls += 1
        detail.update(
            {
                "filler_units": units,
                "prompt_tokens": observed,
                "calibration_calls": calls,
                "calibrated_exact": observed == target,
                "endpoint": getattr(client, "last_endpoint", None),
            }
        )
    except Exception as exc:  # noqa: BLE001 — a rejected window-sized request IS the finding
        detail["error"] = f"{type(exc).__name__}: {exc}"
        detail["overflow_rejected"] = "not_run"
        return Check(
            name="window",
            passed=False,
            disqualifying=True,
            detail=detail,
            note="the window-sized request failed: the serve does not carry the pinned window",
        )

    if observed is None:
        detail["error"] = "the gateway returned no usage.prompt_tokens on the landing call"
        detail["overflow_rejected"] = "not_run"
        return Check(
            name="window",
            passed=False,
            disqualifying=True,
            detail=detail,
            note="usage vanished mid-calibration: nothing here shows a window-sized request landed",
        )
    if observed != target:
        detail["slack_tokens"] = target - observed
        detail["overflow_rejected"] = "not_run"
        return Check(
            name="window",
            passed=False,
            disqualifying=True,
            detail=detail,
            note=(
                f"the calibration never landed on {target}: the largest accepted prompt measured "
                f"{observed} tokens, which does not demonstrate the pinned window. A filler unit "
                "worth more than one token on this vocabulary can make the target unreachable — "
                "check `slope` in the raw log before reading this as a serving fault"
            ),
        )

    # The advisory overflow leg — run ONLY from a prompt that really is at the boundary.
    try:
        over = _prompt_tokens(client, alias, units + 1, extra_body=_probe_extra_body(extra_body))
        detail["overflow_rejected"] = False
        detail["overflow_prompt_tokens"] = over
    except Exception as exc:  # noqa: BLE001
        detail["overflow_rejected"] = True
        detail["overflow_error"] = f"{type(exc).__name__}: {exc}"

    return Check(
        name="window",
        passed=True,
        disqualifying=True,
        detail=detail,
        note="overflow leg is ADVISORY: a gateway may surface the overflow as another 4xx",
    )


def check_constrained_decoding(client: Any, cfg: Any, alias: str) -> Check:
    """The production extraction path over ONE tiny chunk returns a valid claims list.

    This is the json_schema/xgrammar question asked the way production asks it: a serve whose
    stack rejects the constrained decode is DISQUALIFIED, never patched around.
    """
    chunk = make_chunk(
        "tier0-constrained",
        "The HMAC-SHA-256 test vector uses a key of 20 bytes and a digest length of 32 bytes.",
        "en",
    )
    try:
        claims, meta = extract_batch(client, cfg, [chunk])
    except Exception as exc:  # noqa: BLE001
        return Check(
            name="constrained_decoding",
            passed=False,
            disqualifying=True,
            detail={"alias": alias, "error": f"{type(exc).__name__}: {exc}"},
        )
    return Check(
        name="constrained_decoding",
        passed=isinstance(claims, list),
        disqualifying=True,
        detail={
            "alias": alias,
            "n_claims": len(claims),
            "endpoints": meta.get("endpoints"),
            # m4: under free placement the alias says nothing about WHICH engine ran this;
            # `endpoints` is the per-batch attribution and this is the last one observed.
            "last_endpoint": getattr(client, "last_endpoint", None),
            "wall_s": meta.get("wall_s"),
            "request_shape": meta.get("request_shape"),
        },
        note="zero claims is a PASS here: the question is whether the schema decode works",
    )


def _raw_chat_no_temperature(
    client: Any,
    alias: str,
    prompt: str,
    max_tokens: int,
    *,
    extra_body: Mapping[str, Any] | None = None,
) -> str:
    """One /chat/completions call with NO ``temperature`` field in the body.

    `LLMClient.generate` writes ``temperature`` unconditionally (llm.py:886-896, deliberately —
    an extra_body key must never unpin the extractor's 0.0), so the only way to ask "what does
    this serve do when the caller says nothing?" is to build the body here. Still the client's
    own POST: same gateway, same auth, same dispatcher admission ladder.
    """
    body = {
        "model": alias,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        # The caller's probe body — `NO_CACHE` on window 1 (unchanged), and on window 2 the
        # explicit `enable_thinking: false` as well: without it a 64-token budget on the
        # reasoning serve comes back empty three times, which reads as "identical" for the wrong
        # reason. This call is `client._post`, so the OI-407 census cannot see it; the window-2
        # body is pinned by `test_the_w2_temperature_probe_states_enable_thinking`.
        **_probe_extra_body(extra_body),
    }
    resp = client._post(f"{client._openai_base}/chat/completions", body)
    payload = resp.json()
    return str(payload["choices"][0]["message"].get("content") or "")


def check_temperature_pin(
    client: Any, alias: str, *, extra_body: Mapping[str, Any] | None = None
) -> Check:
    """ADVISORY: three identical calls WITHOUT a temperature field — identical ⇒ consistent.

    OI-68's ``--override-generation-config '{"temperature":0.0}'`` is hand-applied and a fresh
    serve does NOT inherit it. This cannot prove the flag; the owner's attestation on the arm
    record is the evidence. It CAN catch an unpinned serve cheaply.
    """
    outs: list[str] = []
    try:
        for _ in range(3):
            outs.append(
                _raw_chat_no_temperature(client, alias, _TEMP_PROMPT, 64, extra_body=extra_body)
            )
    except Exception as exc:  # noqa: BLE001
        return Check(
            name="temperature_pin",
            passed=False,
            disqualifying=False,
            detail={"alias": alias, "error": f"{type(exc).__name__}: {exc}"},
            note="ADVISORY — the owner's attestation is the record",
        )
    detail: dict[str, Any] = {
        "alias": alias,
        "distinct_outputs": len(set(outs)),
        "sample": outs[0][:200],
        # m4: which engine actually answered — the alias alone is misleading under free
        # placement, and three calls can land on two different engines.
        "endpoint": getattr(client, "last_endpoint", None),
    }
    if not any(o.strip() for o in outs):
        # m5: three empty bodies is what a thinking-mode serve returns when a 64-token budget
        # goes entirely to reasoning_content. "Three identical empty strings" is NOT evidence
        # of a pinned temperature, and reading it as one is the same false-PASS class as M2.
        detail["verdict"] = "inconclusive"
        return Check(
            name="temperature_pin",
            passed=False,
            disqualifying=False,
            detail=detail,
            note=(
                "ADVISORY — INCONCLUSIVE: all three responses had empty content (a thinking-mode "
                "serve spending the 64-token budget on reasoning_content looks exactly like "
                "this). Nothing here bears on the temperature pin either way"
            ),
        )
    identical = len(set(outs)) == 1
    detail["verdict"] = "consistent" if identical else "varies"
    return Check(
        name="temperature_pin",
        passed=identical,
        disqualifying=False,
        detail=detail,
        note="ADVISORY — never disqualifying; the owner's serving attestation is the record",
    )


def check_throughput_smoke(
    client: Any,
    alias: str,
    *,
    min_decode_tps: float,
    extra_body: Mapping[str, Any] | None = None,
) -> Check:
    """ONE solo 2048-token generation. SMOKE, not the number: Tier 2 measures it under load.

    M1 again: ``_chat``, not ``generate``. Exactly ONE request must be timed — the empty-length
    retry would silently make this a 2048+4096-token generation whose wall clock is charged to
    a 2048-token reading, and on a thinking-mode serve it would raise instead. ``usage`` is the
    only honest token count either way, and it counts reasoning tokens, which are decode work.
    """
    started = time.perf_counter()
    try:
        choice = client._chat(
            [{"role": "user", "content": "Write a detailed technical description of TCP."}],
            model=alias,
            max_tokens=2048,
            temperature=0.0,
            # The caller's probe body (OI-407 on window 2; unchanged on window 1)
            extra_body=_probe_extra_body(extra_body),
        )
    except Exception as exc:  # noqa: BLE001
        return Check(
            name="throughput_smoke",
            passed=False,
            disqualifying=False,
            detail={"alias": alias, "error": f"{type(exc).__name__}: {exc}"},
            note="ADVISORY smoke reading",
        )
    wall = time.perf_counter() - started
    message = (choice.get("message") or {}) if isinstance(choice, dict) else {}
    text = str(message.get("content") or "")
    usage = getattr(client, "last_usage", None)
    completion = usage.get("completion_tokens") if isinstance(usage, dict) else None
    tps = (float(completion) / wall) if (completion and wall > 0) else None
    return Check(
        name="throughput_smoke",
        passed=bool(tps is not None and tps >= min_decode_tps),
        disqualifying=False,
        detail={
            "alias": alias,
            "completion_tokens": completion,
            "chars": len(text),
            "finish_reason": choice.get("finish_reason") if isinstance(choice, dict) else None,
            "wall_s": wall,
            "decode_tps": tps,
            "min_decode_tps": min_decode_tps,
            "source": "gateway-usage" if completion else "unavailable",
            "endpoint": getattr(client, "last_endpoint", None),  # m4
        },
        note="SMOKE: solo, unloaded; the loaded reading is Tier 2's throughput leg",
    )


def check_embeds_untouched(
    client: Any,
    *,
    embed_aliases: Mapping[str, int | None] | None = None,
    not_probed: Mapping[str, str] | None = None,
    note: str = "probed on /embeddings by FAMILY, never /chat/completions",
) -> Check:
    """The embed families still answer, at their pinned dimensions.

    Topology only (design §2.4 Fable F7): this says the swap did not displace the embed
    engines, NOT that embedding quality is unchanged.

    ``embed_aliases`` defaults to the INGESTION pair — the set an extraction swap must not
    displace, and the only set window 1 can probe. The machine serves either the ingestion set
    or the retrieval set and never both (CLAUDE.md), so window 2 passes the RETRIEVAL pair and
    names the ingestion pair in ``not_probed``: an out-of-phase alias 404s by construction, and
    recording that as a failure would disqualify every window-2 arm for being in its own phase.
    """
    detail: dict[str, Any] = {}
    ok = True
    for alias, dims in (EMBED_ALIASES if embed_aliases is None else embed_aliases).items():
        try:
            failures, dim = client.probe_embedding_endpoint(model=alias, dimensions=dims)
        except Exception as exc:  # noqa: BLE001
            detail[alias] = {"error": f"{type(exc).__name__}: {exc}"}
            ok = False
            continue
        detail[alias] = {"failures": failures, "dim": dim}
        if failures or not dim:
            ok = False
    if not_probed:
        detail["not_probed"] = dict(not_probed)
    return Check(
        name="embeds_untouched",
        passed=ok,
        disqualifying=True,
        detail=detail,
        note=note,
    )


# ------------------------------------------------------------------- window 2 (retrieval)
#
# Why a SECOND FORM rather than a wider window-1 form (found at execution, 2026-09-14T14:35Z):
# every one of tier 0's identity/family checks is INGESTION-SHAPED, and on the retrieval plane
# each fails for a reason that is a property of THIS TIER, not of the serve. The first incumbent
# tier 0 on `w2-retrieval` was DISQUALIFIED on all of them while the plane was provably up
# (family probes 200, thinking as pinned, engine root `Qwen/Qwen3.6-35B-A3B-FP8`) —
# `eval/reports/session-88/e6/w2-retrieval/tier0.incumbent.DISQUALIFIED-w1-form-14h35Z/`:
#
#   * `check_alias_resolves` probes EVERY alias on /chat/completions, so `km-rerank` and both
#     retrieval embedders 404 BY CONSTRUCTION (CLAUDE.md's probe-by-family rule), and the
#     `km-generate` probe went through `probe_chat_family`, which sends no `enable_thinking` —
#     OI-407's empty answer at `finish_reason='length'`, `max_tokens=16`;
#   * `check_identity` / `check_window` read the DISPATCHER's `engine_identity`, which is
#     EXTRACT-ONLY by design (`km/dispatch/server.py`) and empty in the retrieval phase;
#   * `check_embeds_untouched` probes the INGESTION embed pair, which this phase does not serve;
#   * `check_constrained_decoding` runs the EXTRACTOR's guided-json shape at `km-generate`.
#
# The branch is window-gated on `paths.window == W2_RETRIEVAL`, and the w1/w1b BODY is pinned
# byte for byte by a committed golden (`test_tier0.py::test_the_w1_body_is_byte_identical`)
# together with a w1-path test that makes every window-2 reader RAISE if it is reached.

#: The RETRIEVAL embed pair and the dimensions each is probed at — the mirror of `EMBED_ALIASES`
#: for the phase this window runs in. `None` means "send no `dimensions`" (the text embedder is
#: native 1024); the visual embedder is asked for its PINNED `D_v` (migration 0002, addendum B1).
W2_EMBED_ALIASES: dict[str, int | None] = {
    "km-embed-text-retrieval": None,
    "km-embed-visual-retrieval": 1024,
}

#: The dimension both retrieval embedders must answer at. Equal to the host-local sentinel pins
#: (`src/km/common/data/embed_sentinel_km-embed-{text,visual}-retrieval.json`, both `dim 1024`)
#: and to the `vector(1024)` columns the two ANN arms read.
W2_EMBED_DIM = 1024

#: The generation alias. Equal to `arms.GENERATE_ALIAS` / `soak.GENERATE_ALIAS` and pinned so by
#: test; not imported from `soak`, which imports `ocr_arm` -> `arms` -> (deferred) `soak`.
W2_GENERATE_ALIAS = "km-generate"
W2_RERANK_ALIAS = "km-rerank"

#: The family probe's budget on the generation alias. Small on purpose: this asks whether the
#: alias ANSWERS, and a 16-token budget is exactly the shape OI-407 turns into an empty answer
#: when `enable_thinking` is not stated — which is why it is stated.
W2_CHAT_PROBE_MAX_TOKENS = 16

#: Recorded in the body so a reader never has to infer WHICH machine read identified this arm.
W2_IDENTITY_SOURCE = "serving_pin"

#: Why `engine_identity` in a window-2 body is empty, written INTO the body (a reader who finds
#: an empty map must not conclude the engines are down).
W2_IDENTITY_NOTE = (
    "`engine_identity` is the DISPATCHER's map, which is extract-only by design "
    "(km/dispatch/server.py) and names none of the window-2 aliases — it is recorded as read "
    "and is NOT this window's identity. The identity is `serving_pin` (arms.read_serving_pin: "
    "gateway /model/info -> each engine's /v1/models), the same read `arm-register` makes."
)

_W2_CACHE_POSTURE = {
    "/chat/completions": (
        "cache:{no-cache} on every call, beside an EXPLICIT chat_template_kwargs "
        "{enable_thinking: false} (OI-407 — this serve thinks by default): via extra_body for "
        "the family probe (LLMClient.generate_verbose), the window calibration and the "
        "throughput smoke (LLMClient._chat), and written straight into the raw body by "
        "_raw_chat_no_temperature for the temperature-pin check"
    ),
    "/rerank": (
        "cache:{no-cache} written into the body by LLMClient.rerank itself (llm.py:1677-1681) "
        "— zh_probe_pack.probe_rerank_family passes the buster again through extra_body"
    ),
    "/embeddings": (
        "cache:{no-cache} set unconditionally by the client itself (LLMClient._post_embeddings, "
        "llm.py:1053) — the embed family probe and the sentinel probe pass no extra_body"
    ),
}

#: What a window-2 tier 0 says about the load it ran under. The w1 note is about cap-8 self-load
#: on the EXTRACT engines, which this window does not serve at all, and the scorecard collects
#: these notes VERBATIM — a copied w1 string would be a false statement about this reading.
W2_LOAD_NOTE = (
    "SOLO probes on the retrieval/generation set (no self-load): tier 0 asks whether the serve "
    "is measurable at all; the loaded generation readings are the soak's (generate_width) and "
    "tier 2's, never this tier's"
)


def cache_posture_w2() -> dict:
    """What the WINDOW-2 form sends per route (OI-57) — three families, not two."""
    return dict(_W2_CACHE_POSTURE)


def w2_probe_body() -> dict:
    """The ONE ``extra_body`` every window-2 chat probe sends: cache buster + thinking OFF.

    Built once per check and passed down (MINOR-3), so the prompt framing — and therefore the
    constant token offset the chat template adds — is the same on the slope calls, the walk, the
    landing call and the overflow leg.
    """
    return {**NO_CACHE, **thinking_kwargs(False)}


#: Where a window-2 tier 0 reads its PINNED window from, best first. `[composer]` is the
#: section the generation plane's own consumer reads; `[extraction]` is the ingestion plane's and
#: is the fallback only — both are 65535 today, and `check_window` FAILS loudly (never silently)
#: if the pinned number ever diverges from the engine's own row, so this is about reading the
#: right key, not about rescuing a wrong number (round-1 MINOR-1).
W2_WINDOW_KEYS: tuple[tuple[str, str], ...] = (
    ("composer", "context_window_tokens"),
    ("extraction", "context_window_tokens"),
)


def w2_window_default(cfg: Any) -> tuple[int | None, str]:
    """``(window, source)`` for window 2 — ``[composer]`` first, ``[extraction]`` as the fallback.

    ``source`` is RECORDED in the body (``window_source``): a window read from the wrong section
    is exactly the kind of thing a later reader cannot reconstruct from the number alone, both
    sections carrying 65535 today.
    """
    toml = getattr(cfg, "toml", cfg)
    if isinstance(toml, dict):
        for section, key in W2_WINDOW_KEYS:
            value = (toml.get(section) or {}).get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                return value, f"[{section}].{key}"
    return None, "unread: neither [composer] nor [extraction] carries context_window_tokens"


def w2_alias_family(alias: str) -> str | None:
    """The route ``alias`` is probed on in window 2, or None when this tier knows of none.

    CLAUDE.md's probe-by-family rule as a table: a chat alias on /chat/completions, the reranker
    on /rerank (the gateway-root JinaAI route, D-IMPL-14), an embedder on /embeddings. None is
    NOT a pass — the caller records a FAILED check naming the alias, because an alias this tier
    cannot probe by family is one whose reading would be a 404 about the PROBE.
    """
    if alias == W2_GENERATE_ALIAS:
        return "/chat/completions"
    if alias == W2_RERANK_ALIAS:
        return "/rerank"
    if alias in W2_EMBED_ALIASES:
        return "/embeddings"
    return None


def w2_alias_refusal(aliases: Sequence[str]) -> str:
    """Why this alias list cannot be a window-2 tier 0, or ``""`` (round-1 MINOR-4).

    ``aliases[0]`` is load-bearing — the window, constrained-decoding, temperature and
    throughput checks all run on it — and the set must be the PIN's own
    (`arms.W2_SERVING_PIN_ALIASES`), because the identity check reads the pin over exactly
    those four. An operator who reorders or narrows `--aliases` would otherwise calibrate the
    window against the reranker, or register an arm whose identity describes three engines.
    """
    wanted = list(arms_mod.W2_SERVING_PIN_ALIASES)
    if list(aliases) and aliases[0] != W2_GENERATE_ALIAS:
        return (
            f"window 2's single-alias checks (window, temperature, throughput) run on "
            f"aliases[0], which must be {W2_GENERATE_ALIAS!r}, not {aliases[0]!r}"
        )
    if sorted(aliases) != sorted(wanted):
        return (
            f"window 2 probes the SERVING PIN's alias set {wanted} (arms.W2_SERVING_PIN_ALIASES) "
            f"— got {list(aliases)}. The identity check reads the pin over exactly these four, "
            "so a narrower or wider set records an arm whose identity describes another stack"
        )
    return ""


def _probe_generate_family(client: Any, alias: str) -> dict:
    """One 16-token chat on the generation alias, thinking OFF, cache busted.

    NOT `zh_probe_pack.probe_chat_family`: that helper sends no ``chat_template_kwargs``, and on
    the reasoning-parser serve the whole budget goes to the trace — the empty answer that
    disqualified the first w2 tier 0 (OI-407). ``generate_verbose`` (not ``_chat``) is deliberate
    and is the ONE place in this tier that takes the D-IMPL-13 ladder: an alias that answers
    EMPTY at this budget is not resolving as a generation alias, whatever its HTTP status, and
    the ladder's ``LLMEmptyAnswer`` is precisely that reading. ``finish_reason`` is recorded so a
    candidate whose template ignores ``enable_thinking`` reads "thinks despite the flag"
    (``length`` at 16 tokens) rather than "alias down".
    """
    text, finish_reason, stop_reason = client.generate_verbose(
        [{"role": "user", "content": "ping"}],
        model=alias,
        max_tokens=W2_CHAT_PROBE_MAX_TOKENS,
        temperature=0.0,
        extra_body={**NO_CACHE, **thinking_kwargs(False)},
    )
    if not str(text).strip():
        raise RuntimeError(
            f"{alias}: empty content at max_tokens={W2_CHAT_PROBE_MAX_TOKENS} with "
            f"enable_thinking=false (finish_reason={finish_reason!r}) — the alias answered but "
            "produced no answer, which is the OI-407 shape on a serve that thinks anyway"
        )
    return {
        "max_tokens": W2_CHAT_PROBE_MAX_TOKENS,
        "enable_thinking": False,
        "chars": len(text),
        "finish_reason": finish_reason,
        "stop_reason": stop_reason,
    }


def check_alias_resolves_w2(client: Any, alias: str) -> Check:
    """The alias answers on ITS OWN family — chat, /rerank or /embeddings (CLAUDE.md).

    The window-1 form probes every alias on /chat/completions, which is right there (two chat
    aliases) and wrong here (one chat alias, one reranker, two embedders). The reranker and embed
    probes are `zh_probe_pack`'s existing family probes, called by name.
    """
    family = w2_alias_family(alias)
    detail: dict[str, Any] = {"alias": alias, "family": family}
    if family is None:
        return Check(
            name=f"alias_resolves:{alias}",
            passed=False,
            disqualifying=True,
            detail=detail,
            note=(
                "this tier knows no family for that alias, so it cannot be probed at all — "
                "probing it on the wrong route would record a 404 about the PROBE. Name a "
                "window-2 alias (km-generate, km-rerank, the two retrieval embedders)"
            ),
        )
    try:
        if family == "/chat/completions":
            detail.update(_probe_generate_family(client, alias))
        elif family == "/rerank":
            probe_rerank_family(client, alias)
        else:
            dim = probe_embed_family(client, alias, dimensions=W2_EMBED_ALIASES[alias])
            detail["dim"] = dim
            detail["expected_dim"] = W2_EMBED_DIM
            if dim != W2_EMBED_DIM:
                return Check(
                    name=f"alias_resolves:{alias}",
                    passed=False,
                    disqualifying=True,
                    detail=detail,
                    note=(
                        "the embedder answered at another dimension — the engine behind this "
                        "alias was displaced (the pinned D_v is 1024, migration 0002)"
                    ),
                )
    except Exception as exc:  # noqa: BLE001 — a dead alias is a RESULT, not a crash
        detail["error"] = f"{type(exc).__name__}: {exc}"
        # round-1 NOTE-4: an EMPTY answer at this budget with the flag SET is a serve that thinks
        # anyway, not an alias that is down — and the difference decides whether the operator
        # re-serves the engine or fixes the template. `generate_verbose` surfaces neither
        # `finish_reason` nor `reasoning_content` once it raises, so the diagnosis is carried as
        # its own field rather than left inside an error string nobody greps.
        if type(exc).__name__ == "LLMEmptyAnswer" or "empty content" in str(exc):
            detail["finish_reason"] = "length"
            detail["diagnosis"] = (
                "thinks despite enable_thinking=false — the whole budget went to the reasoning "
                "trace and `content` came back empty (OI-407). The alias ANSWERED; probe the "
                "serve three ways (absent / false / true) before reading this as an outage"
            )
        return Check(
            name=f"alias_resolves:{alias}",
            passed=False,
            disqualifying=True,
            detail=detail,
            note=f"probed by FAMILY on {family}, never on another route",
        )
    return Check(
        name=f"alias_resolves:{alias}",
        passed=True,
        disqualifying=True,
        detail=detail,
        note=f"probed by FAMILY on {family}",
    )


def check_identity_w2(
    pin: Mapping[str, Sequence[str]],
    placement_value: str | None,
    aliases: Sequence[str],
    *,
    dispatcher_identity: Mapping[str, Any] | None = None,
    dispatcher_served: Sequence[str] = (),
) -> Check:
    """The `[OPEN-10]` SERVING PIN identifies every window-2 alias, under FREE placement.

    The dispatcher cannot answer this on a generation window: its ``engine_identity`` map is
    built only for ``capability == "extract"`` engines (`km/dispatch/server.py`), so it names
    none of these four aliases and the window-1 `check_identity` reads "no served engine" off an
    empty map. The machine read that DOES identify this plane is the pin `arms.read_serving_pin`
    takes — the gateway's /model/info names each alias's engine, that engine's own /v1/models
    names the weights — which is also this window's ONLY weights carrier (OI-415).

    HOMOGENEITY here is about the GENERATION alias: exactly one root behind ``km-generate``. The
    window-1 sense (two extract engines carrying the same weights) has no counterpart — the four
    window-2 aliases are four DIFFERENT models by design.

    The dispatcher's own served set (`soak.attested_serving_aliases`, the `engines` map) is
    RECORDED beside the pin: it is what `arm-register`'s exit-3 plane doors read, so a tier 0
    that did not record it would leave the operator guessing why registration refused.
    """
    served = [a for a in aliases if list(pin.get(a) or [])]
    unserved = [a for a in aliases if a not in served]
    roots = sorted(set(pin.get(W2_GENERATE_ALIAS) or []))
    homogeneous = len(roots) == 1
    free = placement_value == "free"
    detail: dict[str, Any] = {
        "serving_pin": {a: sorted(pin.get(a) or []) for a in aliases},
        "identity_source": W2_IDENTITY_SOURCE,
        "served": served,
        "placement": placement_value,
        "homogeneous": homogeneous,
        "generate_alias": W2_GENERATE_ALIAS,
        "generate_roots": roots,
        "dispatcher_engine_identity": dict(dispatcher_identity or {}),
        "dispatcher_served_aliases": list(dispatcher_served),
    }
    why: list[str] = []
    if unserved:
        why.append(f"no weights came back for {unserved}")
    if not homogeneous:
        why.append(
            f"{W2_GENERATE_ALIAS} reports {roots or 'no root'} — an arm is measured against ONE "
            "set of generation weights"
        )
    if not free:
        why.append(f"placement is {placement_value!r}, not 'free'")
    if why:
        detail["why"] = "; ".join(why)
    return Check(
        name="identity",
        passed=bool(not unserved and homogeneous and free),
        disqualifying=True,
        detail=detail,
        note=(
            "read from the [OPEN-10] serving pin (gateway /model/info -> engine /v1/models), "
            "NOT from km-dispatch, whose engine_identity map is extract-only by design"
        ),
    )


def check_constrained_decoding_w2(cfg: Any) -> Check:
    """WITHHELD: the window-2 generation path sends no guided shape, so there is nothing to probe.

    The window-1 check runs the PRODUCTION extraction path — ``guided_json`` off the extractor
    schema, gated by ``[extraction].guided_json_enabled``. Window 2's consumers of
    ``km-generate`` are the router (`retrieval/router.py`), the composer (`retrieval/composer.py`)
    and the rerank translator (`retrieval/rerank_translate.py`), and NONE of them sends
    ``guided_json`` / ``guided_regex`` / ``response_format`` (grep over `src/km`, session 88: the
    only guided sites are in `claims/extract.py`). Running the EXTRACTOR's schema against
    ``km-generate`` — what the w1 form did here — measures the extraction path on a serve that
    does not run it.

    ``passed=None`` is WITHHELD, never a PASS: a PASS printed for a check that measured nothing
    is OI-386's class, and ``disqualifying=False`` keeps a withheld reading out of
    ``disqualified``.
    """
    toml = getattr(cfg, "toml", cfg)
    enabled = (
        bool((toml.get("extraction") or {}).get("guided_json_enabled"))
        if isinstance(toml, dict)
        else None
    )
    return Check(
        name="constrained_decoding",
        passed=None,
        disqualifying=False,
        detail={
            "probed": False,
            "generation_path_sites": [
                "src/km/retrieval/router.py",
                "src/km/retrieval/composer.py",
                "src/km/retrieval/rerank_translate.py",
            ],
            "extraction_guided_json_enabled": enabled,
        },
        note=(
            "WITHHELD: no guided decoding on the generation path — the retrieval/generation "
            "consumers of km-generate send no guided_json/response_format, so there is no "
            "constrained decode to exercise. The extractor's schema belongs to the ingestion "
            "window's serve, not this one"
        ),
    )


#: The fields of a vLLM model card a window-2 record keeps (see :func:`engine_model_row`).
_MODEL_ROW_KEYS = ("id", "root", "object", "owned_by", "created", "max_model_len")


def engine_model_row(
    api_base: str,
    alias: str,
    *,
    served_name: str | None = None,
    get: Any = None,
    timeout_s: float = 8.0,
) -> dict:
    """The ``/v1/models`` ROW an engine publishes for ``alias`` — ``{}`` when it names another.

    Matched on ``id == served_name`` (the gateway route's upstream served name, session 130 lane
    SERVENAME); ``None`` means the alias itself (the old layout). An empty name matches nothing.

    The same read the pin makes (`arms.engine_weights` keeps only ``data[].root``, matched on
    ``id == alias``); this keeps the whole row, which is where vLLM publishes ``max_model_len``
    (the value `km-dispatch` reads for the extract engines, `server.py`). Window 2's window check
    has no other source: the dispatcher's identity map names none of these aliases.

    Never raises — an unreadable engine is a GAP the caller records, and the window check then
    fails by name rather than by traceback.
    """
    # OI-422 (b): the ONE serving reader (`km.common.serving`, the module `arms` re-exports too),
    # not a private copy. It never raises — an unreadable engine reads None and lands as `{}`
    # below, exactly where the old raising reader's exception was caught. The try stays for an
    # injected `get` that does raise.
    fetch = get or (lambda url: http_get_json(url, timeout_s=timeout_s))
    try:
        body = fetch(str(api_base).rstrip("/") + MODELS_PATH)
    except Exception:  # noqa: BLE001 — recorded by the caller, never raised
        return {}
    rows = (body or {}).get("data") if isinstance(body, dict) else None
    want = alias if served_name is None else served_name
    for row in rows or []:
        if want and isinstance(row, dict) and str(row.get("id") or "") == want:
            # The FIELDS, not the card: vLLM's row carries a ~20-line `permission` array that
            # says nothing about the serve and would be the longest block in the record.
            return {k: v for k, v in row.items() if k in _MODEL_ROW_KEYS}
    return {}


def w2_serving_read(
    *,
    get: Any = None,
    timeout_s: float = 8.0,
    row_aliases: Sequence[str] = (W2_GENERATE_ALIAS,),
) -> tuple[dict[str, list[str]], dict[str, Any], dict[str, dict]]:
    """``(pin, pin_source, model_rows)`` — the `[OPEN-10]` read, plus ``row_aliases``' model rows.

    The pin is `arms.read_serving_pin`, CALLED rather than re-derived: this tier and the arm
    record must not be able to disagree about what the plane is serving. ``pin_source`` already
    carries the per-alias ``api_base`` the gateway routed to, so the rows cost one GET each and
    no second gateway read.
    """
    pin, source = arms_mod.read_serving_pin(get=get, timeout_s=timeout_s)
    rows: dict[str, dict] = {}
    # ONLY the aliases asked for (round-1 NOTE-2): the window check reads `km-generate`'s row and
    # nothing reads the other three, so fetching them was three GETs whose answers were dropped.
    for alias in row_aliases:
        api_base = (source.get("api_base") or {}).get(alias)
        served = (source.get("served_name") or {}).get(alias)
        if api_base:
            rows[alias] = engine_model_row(
                str(api_base),
                alias,
                served_name=str(served) if served is not None else None,
                get=get,
                timeout_s=timeout_s,
            )
    return pin, source, rows


def _sentinel_shas() -> dict[str, str | None]:
    """The sha256 of each retrieval sentinel pin, or None when the host has none (NOTE-2).

    The pins are HOST-LOCAL and gitignored (they carry an embedding vector, NFR-1), so the sha
    is the only thing a record may carry — and `probe_embedding_endpoint` silently drops a
    reference whose dim does not match, so "which reference did this run compare against" is a
    question the record has to answer.
    """
    out: dict[str, str | None] = {}
    for alias in W2_EMBED_ALIASES:
        path = Path(km_data_dir()) / f"embed_sentinel_{alias}.json"
        out[alias] = sha256_file(path) if path.exists() else None
    return out


def km_data_dir() -> Path:
    """``src/km/common/data`` — where the host-local embed sentinel pins live."""
    import km.common as km_common

    return Path(km_common.__file__).resolve().parent / "data"


# --------------------------------------------------------------------------- the tier


def _hosts_urls(cfg: Any) -> dict[str, str]:
    """``[hosts.urls]`` — alias -> ``host:port``, from the config the DISPATCHER reads.

    Not a second copy of where the engines live: this is the same table `km host-probe` scrapes
    (`km/cli/main.py:3646`) and `km.dispatch.config.load_dispatch` admits against. Accepts either
    a loaded config object (``cfg.toml``) or a plain toml mapping.
    """
    toml = getattr(cfg, "toml", cfg)
    if not isinstance(toml, dict):  # pragma: no cover - a config shape nobody passes today
        return {}
    return dict((toml.get("hosts") or {}).get("urls") or {})


#: How many times :func:`gateway_routes` reads ``/model/info`` before it records a gap (r655 Fable
#: r1 MINOR-2): one retry, so a single dropped GET does not cost a soak its identity at one end.
GATEWAY_ROUTE_ATTEMPTS = 2

#: ``served_name_source`` values on an :func:`engine_versions` row (r655 Fable r1 MINOR-2):
#: ``gateway`` — matched on the route mirror's served name; ``alias-fallback`` — a gateway read was
#: asked for but gave no route for this alias (``route_gap`` says why), so the alias was matched;
#: ``alias`` — no gateway read was asked for (the window-1 path), the pre-session-130 rule.
SERVED_NAME_SOURCES = ("gateway", "alias-fallback", "alias")


class RouteRead(NamedTuple):
    """What :func:`gateway_routes` read: the routes it found and, when it found none, why."""

    routes: dict[str, GatewayRoute]
    gap: str | None


def gateway_routes(
    aliases: Sequence[str],
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    get: Any = None,
    timeout_s: float = 8.0,
    attempts: int = GATEWAY_ROUTE_ATTEMPTS,
) -> RouteRead:
    """``RouteRead({alias: GatewayRoute(api_base, served_name)}, gap)`` off the GATEWAY's route mirror.

    OI-655: since R-130-20 one embed engine per family serves BOTH phase aliases under the served
    name ``km-embed-text`` / ``km-embed-visual``, so the engine's ``/v1/models`` id is no longer
    the alias. The route is read from `km.common.serving.gateway_alias_routes` (session 130 lane
    SERVENAME — the read `arms.read_serving_pin` makes): ``/model/info`` GETs only, never an engine
    call (R-118-26). Credentials come from ``KM_LLM_BASE_URL`` / ``KM_LLM_API_KEY`` exactly as
    `arms.read_serving_pin` takes them. The route's ``api_base`` is returned beside the name so
    :func:`engine_versions` can refuse a ``[hosts.urls]`` row that is not the routed engine.

    Only the aliases asked for are returned, and only those the gateway routes. ``gap`` is None
    when the mirror answered with at least one route, else the reason (no gateway configured, an
    exception, an empty / unreadable answer) after ``attempts`` reads. Never raises. A duplicated
    gateway ``model_name`` keeps its LAST row (OI-657, inherited from the shared reader).
    """
    if not aliases:
        return RouteRead({}, None)
    base_url = base_url if base_url is not None else os.environ.get("KM_LLM_BASE_URL")
    api_key = api_key if api_key is not None else os.environ.get("KM_LLM_API_KEY")
    if not base_url:
        return RouteRead({}, "no gateway configured (KM_LLM_BASE_URL unset)")
    gap = "gateway /model/info unread"
    for _ in range(max(1, attempts)):
        try:
            routes = gateway_alias_routes(base_url, api_key, get=get, timeout_s=timeout_s)
        except Exception as exc:  # noqa: BLE001 - a gap, never raised
            gap = f"gateway /model/info unreadable: {exc}"
            continue
        if routes:
            return RouteRead({a: routes[a] for a in aliases if a in routes}, None)
        gap = "gateway /model/info unreadable or empty (no route rows)"
    return RouteRead({}, gap)


def _host_port(url: str) -> tuple[str, int | None]:
    """``(lower-cased host, port)`` of ``url``; a bare ``host:port`` is read as ``http://host:port``."""
    u = url if "://" in url else f"http://{url}"
    parts = urlsplit(u)
    try:
        port = parts.port
    except ValueError:
        port = None
    return ((parts.hostname or "").lower(), port)


def resolve_ipv4(name: str) -> str | None:
    """The LOCAL resolver's IPv4 for ``name`` (/etc/hosts pins gpu-host / spark-N), None if unresolved.

    The same comparison `scripts/w9/serve-r118/route_check.py` makes: ``gpu-host`` and
    ``gpu-host.local`` are one host. A name lookup, never an engine call. Never raises.
    """
    try:
        return socket.gethostbyname(name)
    except Exception:  # noqa: BLE001
        return None


def route_mismatch(hosts_url: str, api_base: str, *, resolve: Any = None) -> str | None:
    """Why the ``[hosts.urls]`` row is NOT the engine the gateway routes to — None when it is.

    r655 Fable r1 MINOR-3: a FAMILY served name (``km-embed-text``) is less specific than the
    alias was, so the only thing tying an engine read to the gateway's engine is the URL. Equal
    ``(host, port)`` match outright; otherwise both hosts are resolved and ``(ipv4, port)`` must be
    equal. A host that does not resolve cannot be shown to be the route, and refuses.
    """
    kh, kp = _host_port(hosts_url)
    gh, gp = _host_port(api_base)
    if (kh, kp) == (gh, gp):
        return None
    if kp != gp:
        return f"[hosts.urls] {hosts_url} is not the gateway route {api_base} (port differs)"
    resolve = resolve or resolve_ipv4
    ki, gi = resolve(kh) if kh else None, resolve(gh) if gh else None
    if ki is None or gi is None:
        return (
            f"[hosts.urls] {hosts_url} cannot be shown to be the gateway route {api_base} "
            "(a host does not resolve locally)"
        )
    if ki != gi:
        return f"[hosts.urls] {hosts_url} ({ki}) is not the gateway route {api_base} ({gi})"
    return None


def engine_versions(
    urls: Mapping[str, str],
    aliases: Sequence[str],
    *,
    unserved: Sequence[str] = (),
    routes: Mapping[str, GatewayRoute] | None = None,
    route_gap: str | None = None,
    resolve: Any = None,
    client: Any = None,
    timeout_s: float = VERSION_TIMEOUT_S,
) -> dict[str, dict]:
    """Each SERVED engine's vLLM build string, READ FROM THE ENGINE `[X11][W8]`.

    ``aliases`` is the SERVED list (plan §2.6 [X11](i): "tier 0 queries each SERVED engine's
    /version"), and ``unserved`` names the configured aliases the dispatcher reports as down in
    THIS arm. An unserved alias is never probed: it would record a bare "/version unreadable"
    that a scorecard rule reading "build absent on either arm" cannot tell apart from a served
    engine that failed to answer, and would then withhold the throughput rows of a legitimately
    one-engine arm (w1's `tier3.one-engine` incumbent replicate, OI-286/289). It is recorded
    instead with ``served: False`` and the reason, and every row carries a ``served`` key so the
    two states are distinguishable without inference.

    Why a machine read at all: the cross-arm build equality is a zero-tolerance rule, and
    CLAUDE.md requires such a rule to name a NON-MODEL mechanism. The typed
    ``attestation.vllm_build`` is not one — it is free text an operator pastes (the w1 incumbent's
    reads ``"vllm-0.11.2.dev280+… (both engines; km-ocr r34-1a7cf0b2)"``), so two arms on ONE
    build can differ by formatting and two arms on DIFFERENT builds can match by copy-paste.
    ``/version`` is the engine's own answer.

    Why ``/v1/models`` as well: gpu-host SHARES ports across the two phase sets (km-extract-1 and
    km-generate are both :8000; the embeds both :8002/:8003) and ``/version`` carries no model
    label, so a read under one alias can silently be the OTHER phase's engine — the same
    shared-port confound `km host-probe` resolves by keying on ``model_name``. ``/v1/models``
    names who answered, and unless it names THIS alias's SERVED NAME the build is recorded as
    ``build_raw`` only: ``build`` stays ``None`` so no equality can be gated on a value read off
    the wrong engine.

    ``routes`` (OI-655) maps an alias to its gateway route (:func:`gateway_routes`); the
    ``/v1/models`` id is matched against the route's UPSTREAM served name, never the alias
    (R-130-20: the embed aliases are served as ``km-embed-text`` / ``km-embed-visual``), and the
    ``[hosts.urls]`` row must BE the routed engine (:func:`route_mismatch`) or nothing is read and
    the row stays unconfirmed. An alias with no route keeps the alias rule; the row then records
    ``served_name_source`` ``alias-fallback`` (a gateway read was asked for, ``route_gap`` says
    why it gave nothing) or ``alias`` (``routes=None``: no gateway read asked for). An empty
    served name matches nothing.

    Construct validity (owner rule, session 70) for the value this feeds — the throughput rows'
    cross-arm equality:

    * **(a) What model property moves it** — none. It is deliberately a property of the SERVE,
      not of the weights: it exists so a throughput comparison across two builds is withheld
      instead of read (w1 mixed 171 tok/s on 0.11.2 with 84.6 on 0.19.1rc1).
    * **(b) What else moves it** — an engine restarted onto a new image mid-window, and the
      shared-port ambiguity above (closed by the identity confirmation).
    * **(c) Ceiling/floor** — not a scale: it is an equality, and its only outcomes are equal,
      different, or unread. Unread is a WITHHOLD, never a pass.

    Never raises: an unreachable engine, a non-200, or an alias with no ``[hosts.urls]`` row
    records the gap by name. A missing build is an absent reading, which the scorecard withholds
    on — silence must not read as agreement.
    """
    http = client
    close = False
    if http is None:  # pragma: no cover - exercised live, not in the unit tests
        import httpx

        http = httpx.Client()
        close = True
    try:
        out: dict[str, dict] = {}
        for alias in unserved:
            out[alias] = {
                "url": urls.get(alias),
                "build": None,
                "build_raw": None,
                "served_ids": [],
                "identity_confirmed": False,
                "served": False,
                "served_name": None,
                "served_name_source": None,
                "error": "not served in this arm (dispatcher engine_identity absent or None)",
            }
        for alias in aliases:
            route = (routes or {}).get(alias)
            if route is not None:
                served_name: str = route.served_name
                source = "gateway"
            else:
                served_name = alias
                source = "alias" if routes is None else "alias-fallback"
            hostport = urls.get(alias)
            if not hostport:
                out[alias] = {
                    "url": None,
                    "build": None,
                    "build_raw": None,
                    "served_ids": [],
                    "identity_confirmed": False,
                    "served": True,
                    "served_name": served_name,
                    "served_name_source": source,
                    "error": f"no [hosts.urls] row for {alias}",
                }
                continue
            # The same normalisation `km host-probe` applies: a bare host:port is the on-prem
            # LAN form; an entry that already carries a scheme is used verbatim.
            base = (
                hostport if hostport.startswith(("http://", "https://")) else f"http://{hostport}"
            ).rstrip("/")
            out[alias] = _one_engine_version(
                http,
                alias,
                base,
                served_name=served_name,
                source=source,
                route_gap=route_gap if source == "alias-fallback" else None,
                mismatch=(
                    route_mismatch(hostport, route.api_base, resolve=resolve or resolve_ipv4)
                    if route is not None
                    else None
                ),
                timeout_s=timeout_s,
            )
        return out
    finally:
        if close:  # pragma: no cover - live path only
            http.close()


def _one_engine_version(
    http: Any,
    alias: str,
    base: str,
    *,
    served_name: str | None = None,
    source: str = "alias",
    route_gap: str | None = None,
    mismatch: str | None = None,
    timeout_s: float,
) -> dict:
    """One engine's ``/version`` + ``/v1/models`` read. See :func:`engine_versions`.

    The engine row is matched on ``served_name`` (the gateway's upstream name, OI-655); ``None``
    means the alias itself, and an empty name matches nothing. A ``mismatch`` (the
    ``[hosts.urls]`` row is not the routed engine) refuses BEFORE any engine read. An unconfirmed
    row whose name came from ``alias-fallback`` names the GATEWAY gap, never the engine.
    """
    want = alias if served_name is None else served_name
    row: dict[str, Any] = {
        "url": base,
        "build": None,
        "build_raw": None,
        "served_ids": [],
        "identity_confirmed": False,
        # This row was read because the dispatcher reports the alias as serving; an alias that
        # is NOT served never reaches here (see :func:`engine_versions`).
        "served": True,
        "served_name": want,
        "served_name_source": source,
        "error": None,
    }
    if mismatch:
        row["error"] = f"{mismatch} — the engine at this URL is not the alias's, so nothing is read"
        return row
    try:
        resp = http.get(f"{base}/version", timeout=timeout_s)
        resp.raise_for_status()
        raw = (resp.json() or {}).get("version")
        row["build_raw"] = None if raw is None else str(raw)
    except Exception as exc:  # noqa: BLE001 - a gap is recorded, never raised
        row["error"] = f"/version unreadable: {exc}"
        return row
    try:
        resp = http.get(f"{base}/v1/models", timeout=timeout_s)
        resp.raise_for_status()
        row["served_ids"] = [str(m.get("id")) for m in (resp.json() or {}).get("data") or []]
    except Exception as exc:  # noqa: BLE001
        row["error"] = f"/v1/models unreadable, so who answered is unknown: {exc}"
        return row
    if want and want in row["served_ids"]:
        row["identity_confirmed"] = True
        row["build"] = row["build_raw"]
    elif source == "alias-fallback":
        row["error"] = (
            f"{base} answered as {row['served_ids']}; the served name for {alias} was NOT READ "
            f"from the gateway ({route_gap or 'no route for this alias'}), so the alias was "
            "matched instead — a gateway read gap, not evidence the engine changed"
        )
    else:
        named = alias if want == alias else f"{alias} (served as {want!r})"
        row["error"] = (
            f"{base} answered as {row['served_ids']}, not {named} — a shared-port cross-phase "
            "read, so its build is NOT this alias's and stays unusable for the cross-arm "
            "equality"
        )
    return row


def _disqualified(checks: Sequence[Check]) -> str | None:
    """The name of the FIRST disqualifying FAILURE, or None.

    ``passed is False``, never ``not passed``: a WITHHELD check (``passed is None``, round-1
    MINOR-1) measured nothing, and "nothing was measured" must not read as "the serve failed".
    Withheld checks are written ``disqualifying=False`` as well, so this is belt and braces.
    """
    return next((c.name for c in checks if c.disqualifying and c.passed is False), None)


def run_tier0(
    paths: RunPaths,
    *,
    client: Any,
    cfg: Any,
    dispatch_url: str | None,
    aliases: list[str],
    window: int,
    min_decode_tps: float,
    identity: dict | None = None,
    placement_value: str | None = None,
    versions: dict | None = None,
    serving_get: Any = None,
    snapshot: Mapping[str, Any] | None = None,
    window_source: str | None = None,
) -> dict:
    """Run every Tier-0 check and write ``tier0/tier0.json``. Returns the body.

    ``disqualified`` is the name of the FIRST disqualifying failure (checks run in the design's
    cheap-first order), or None. No arm stamp: tier 0 precedes registration (F6).

    ``paths.window == W2_RETRIEVAL`` takes the RETRIEVAL form (`_run_tier0_w2`) — a different
    plane, different families, a different identity source. Every other window runs the code
    below unchanged, and its body is pinned byte for byte by a committed golden.
    """
    if paths.window == W2_RETRIEVAL:
        return _run_tier0_w2(
            paths,
            client=client,
            cfg=cfg,
            dispatch_url=dispatch_url,
            aliases=aliases,
            window=window,
            min_decode_tps=min_decode_tps,
            identity=identity,
            placement_value=placement_value,
            versions=versions,
            serving_get=serving_get,
            snapshot=snapshot,
            window_source=window_source,
        )
    ident = identity if identity is not None else engine_identity(dispatch_url)
    place = placement_value if placement_value is not None else placement(dispatch_url)
    served = served_extract_engines(ident, aliases)
    # [X11](i): the read is over the SERVED engines only; the configured-but-unserved aliases
    # are recorded as `served: False` rather than probed into a misleading unreadable row.
    builds = (
        versions
        if versions is not None
        else engine_versions(
            _hosts_urls(cfg),
            served,
            unserved=[a for a in aliases if a not in served],
        )
    )

    checks: list[Check] = [check_alias_resolves(client, alias) for alias in aliases]
    checks.append(check_identity(ident, place, aliases))
    checks.append(check_window(client, aliases[0], ident, window=window))
    checks.append(check_constrained_decoding(client, cfg, aliases[0]))
    checks.append(check_temperature_pin(client, aliases[0]))
    checks.append(check_throughput_smoke(client, aliases[0], min_decode_tps=min_decode_tps))
    checks.append(check_embeds_untouched(client))
    checks.append(check_config_overlay())

    disqualified = _disqualified(checks)
    body = {
        "tier": "tier0",
        "window_name": paths.window,
        "arm": paths.arm,
        "aliases": list(aliases),
        "served_extract_engines": served,
        "self_load_width": 8 * max(len(served), 1),
        "engine_identity": ident,
        # `[X11][W8]`: the MACHINE-READ vLLM build per engine, from the engine's own /version.
        # The scorecard withholds the throughput rows when the two arms' values differ or either
        # is absent — window-scoped to schema-2 windows `[Y4]`, since w1's tier0.json has no
        # such block and a re-render of w1 must be unchanged.
        "versions": builds,
        # When the dispatcher reports NO served extract engine (a dark dispatcher answers with
        # an EMPTY identity, so every alias is unserved by absence rather than by a None value),
        # nothing is probed and every `versions` row is a `served: False` placeholder. Say so in
        # the record rather than leaving a reader to infer an empty read from the rows.
        **(
            {"versions_skipped": "no served engine; identity check disqualifies this arm"}
            if not served
            else {}
        ),
        "placement": place,
        "dispatch_url": dispatch_url,
        "context_window_tokens": window,
        "min_decode_tps": min_decode_tps,
        "cache_posture": cache_posture(),
        "config_source": CONFIG_SOURCE,  # m2
        "load_note": LOAD_NOTE,
        "checks": [c.to_json() for c in checks],
        "disqualified": disqualified,
        "ran_utc": utc_now(),
    }
    write_json(paths.tier("tier0") / "tier0.json", body)
    return body


def _run_tier0_w2(
    paths: RunPaths,
    *,
    client: Any,
    cfg: Any,
    dispatch_url: str | None,
    aliases: list[str],
    window: int,
    min_decode_tps: float,
    identity: dict | None = None,
    placement_value: str | None = None,
    versions: dict | None = None,
    serving_get: Any = None,
    snapshot: Mapping[str, Any] | None = None,
    window_source: str | None = None,
) -> dict:
    """Tier 0 on the RETRIEVAL/GENERATION plane. See the window-2 section header for WHY.

    Differences from the window-1 form, each one a property of the plane:

    * every alias is probed on ITS family (chat / ``/rerank`` / ``/embeddings``);
    * identity is the `[OPEN-10]` SERVING PIN, not the dispatcher's extract-only map — which is
      still recorded, as read, under ``engine_identity`` so the existing scorecard comparison
      against the arm record (also the dispatcher's map on this window) stays honest (round-1
      MAJOR-1);
    * ``versions`` carries ``km-generate`` ONLY. Two build rules are written for the two EXTRACT
      engines — `arms.tier0_confirmed_builds` refuses `len > 1` at exit 3, and the scorecard's
      `_build_equality_why` withholds the throughput rows on the same shape — and the three
      sibling engines are different models on a different GPU whose builds those rules are not
      about (round-1 MAJOR-2). The siblings' ``/version`` reads are RECORDED under
      ``sibling_versions``, which no reader scans;
    * the constrained-decoding check is WITHHELD (there is no guided shape on this path);
    * the embed check probes the RETRIEVAL pair; the ingestion pair is out of phase and is named
      as not probed rather than recorded as a failure.
    """
    refusal = w2_alias_refusal(aliases)
    if refusal:
        raise ValueError(refusal)
    gen = aliases[0]
    snap = dict(snapshot) if snapshot is not None else dispatch_snapshot(dispatch_url)
    ident = identity if identity is not None else dict(snap.get("engine_identity") or {})
    if placement_value is not None:
        place: str | None = placement_value
    else:
        place = None if snap.get("placement") is None else str(snap.get("placement"))
    # MINOR-6: the dispatcher-side served set is the `engines` map (lane E2's reader), called by
    # name so this tier and `arm-register`'s exit-3 plane door cannot disagree about it.
    from model_validator import soak as soak_mod

    dispatcher_served = soak_mod.attested_serving_aliases(snap, list(aliases))
    generate_cap = ((snap.get("engines") or {}).get(gen) or {}).get("cap")

    pin, pin_source, model_rows = w2_serving_read(get=serving_get, row_aliases=(gen,))
    gen_row = dict(model_rows.get(gen) or {})
    served = [a for a in aliases if list(pin.get(a) or [])]

    urls = _hosts_urls(cfg)
    # OI-655: the engine ids are matched on the gateway's UPSTREAM served name, which the pin read
    # above already took off the route mirror (`pin_source["served_name"]`) — no second gateway
    # read. An alias with no gateway route is left out and keeps the alias rule.
    routed = pin_source.get("api_base") or {}
    names = pin_source.get("served_name") or {}
    routes = {
        a: GatewayRoute(api_base=str(b), served_name=str(names.get(a, a)))
        for a, b in routed.items()
        if b
    }
    route_gap = None if routes else "the serving pin's gateway read gave no route"
    builds = (
        versions
        if versions is not None
        else engine_versions(
            urls,
            [gen] if gen in served else [],
            unserved=[] if gen in served else [gen],
            routes=routes,
            route_gap=route_gap,
        )
    )
    siblings = [a for a in aliases if a != gen]
    sibling_builds = engine_versions(
        urls,
        [a for a in siblings if a in served],
        unserved=[a for a in siblings if a not in served],
        routes=routes,
        route_gap=route_gap,
    )

    probe_body = w2_probe_body()
    checks: list[Check] = [check_alias_resolves_w2(client, alias) for alias in aliases]
    checks.append(
        check_identity_w2(
            pin,
            place,
            aliases,
            dispatcher_identity=ident,
            dispatcher_served=dispatcher_served,
        )
    )
    checks.append(
        check_window(
            client,
            gen,
            # A row that exists but carries no `max_model_len` is the SAME fact as no row:
            # nothing was read. Passing it through would report "the served max_model_len is not
            # the pinned window", which names the 65536 class for a read that never happened.
            {gen: gen_row} if gen_row.get("max_model_len") is not None else {},
            window=window,
            extra_body=probe_body,
            absent_note=(
                f"{gen} published no /v1/models row naming itself, or none carrying "
                f"max_model_len, at the engine the gateway routes it to "
                f"({(pin_source.get('api_base') or {}).get(gen) or 'no route'}) — on this window "
                "the engine's own row is the only source for max_model_len, the dispatcher's "
                "identity map being extract-only. Serve the alias and re-probe"
            ),
        )
    )
    checks.append(check_constrained_decoding_w2(cfg))
    checks.append(check_temperature_pin(client, gen, extra_body=probe_body))
    checks.append(
        check_throughput_smoke(client, gen, min_decode_tps=min_decode_tps, extra_body=probe_body)
    )
    checks.append(
        check_embeds_untouched(
            client,
            embed_aliases=W2_EMBED_ALIASES,
            not_probed={
                a: "out of phase, not probed (the machine serves one embed set at a time)"
                for a in EMBED_ALIASES
            },
            note=(
                "the RETRIEVAL embed pair, probed on /embeddings by FAMILY; the sentinel "
                "references are host-local pins recorded by sha256 (NFR-1)"
            ),
        )
    )
    checks[-1].detail["sentinel_pins_sha256"] = _sentinel_shas()
    checks.append(check_config_overlay())

    body = {
        "tier": "tier0",
        "window_name": paths.window,
        # The FORM this body was written in — the key a later reader checks before assuming an
        # ingestion shape. No existing reader looks for it (round-1 NOTE-1).
        "window_form": W2_RETRIEVAL,
        "arm": paths.arm,
        "aliases": list(aliases),
        "served_aliases": served,
        # Kept, and EMPTY: this plane serves no extract engine, and writing the four retrieval
        # aliases here would feed `served_extract_engines`' name to readers that mean extract.
        "served_extract_engines": [],
        "dispatcher_served_aliases": dispatcher_served,
        "generate_alias": gen,
        "generate_dispatch_cap": generate_cap,
        "identity_source": W2_IDENTITY_SOURCE,
        "identity_note": W2_IDENTITY_NOTE,
        "engine_identity": ident,
        "serving_pin": pin,
        "serving_pin_source": pin_source,
        "generate_model_row": gen_row,
        # `[X11][W8]`, km-generate ONLY (MAJOR-2): the one engine whose decode speed the
        # throughput bars read and the one alias a candidate arm is allowed to move.
        "versions": builds,
        # RECORDED, never gated: the three retrieval siblings' own /version reads.
        "sibling_versions": sibling_builds,
        **(
            {"versions_skipped": f"{gen} is not served; the identity check disqualifies this arm"}
            if gen not in served
            else {}
        ),
        "placement": place,
        "dispatch_url": dispatch_url,
        "context_window_tokens": window,
        # WHICH key the pinned window was read from (round-1 MINOR-1) — `[composer]` on this
        # plane, `[extraction]` only as a fallback, or the operator's own `--window-tokens`.
        "window_source": window_source or "unrecorded (the caller passed the window)",
        "min_decode_tps": min_decode_tps,
        "min_decode_tps_source": (
            "[extraction].min_decode_tps — an EXTRACT-plane floor; the window-2 smoke is "
            "advisory either way and no bar reads it"
        ),
        "cache_posture": cache_posture_w2(),
        "config_source": CONFIG_SOURCE,
        "load_note": W2_LOAD_NOTE,
        "checks": [c.to_json() for c in checks],
        "disqualified": _disqualified(checks),
        "ran_utc": utc_now(),
    }
    write_json(paths.tier("tier0") / "tier0.json", body)
    return body


# ------------------------------------------------------------------------------- CLI


def _cmd_tier0(args: argparse.Namespace) -> int:
    from km.claims.extract import _ext_cfg
    from km.common.config import load_config
    from km.common.llm import LLMClient

    cfg = load_config()
    ext = _ext_cfg(cfg)
    client = LLMClient(cfg)
    client.require_ready()
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)
    aliases = [a.strip() for a in str(args.aliases or extract_alias_csv()).split(",") if a.strip()]
    if args.window == W2_RETRIEVAL:
        refusal = w2_alias_refusal(aliases)
        if refusal:
            print(f"tier0: {refusal}", file=sys.stderr)
            return 2
    # MINOR-1: on window 2 the pinned window comes from `[composer]` — the section the
    # GENERATION plane's own consumer reads — with `[extraction]` as the fallback and the
    # operator's flag winning over both. The key that was read is recorded in the body.
    window_tokens: int | None = args.window_tokens
    window_source = "--window-tokens"
    if window_tokens is None and args.window == W2_RETRIEVAL:
        window_tokens, window_source = w2_window_default(cfg)
    if window_tokens is None:
        window_tokens = int(ext["context_window_tokens"])
        window_source = "[extraction].context_window_tokens"
    try:
        body = run_tier0(
            paths,
            client=client,
            cfg=cfg,
            dispatch_url=args.dispatch_url or client.dispatch_url,
            aliases=aliases,
            window=int(window_tokens),
            min_decode_tps=float(args.min_decode_tps or ext["min_decode_tps"]),
            window_source=window_source,
        )
    except ValueError as exc:  # the window-2 alias contract, reached by a library caller
        print(f"tier0: {exc}", file=sys.stderr)
        return 2
    for check in body["checks"]:
        # WITHHELD (`passed is None`) is printed BY NAME: it is neither a pass nor a warning,
        # and printing it as either is the OI-386 class this tier exists to avoid (MINOR-1).
        if check["passed"] is None:
            flag = "WITHHELD"
        elif check["passed"]:
            flag = "PASS"
        else:
            flag = "FAIL" if check["disqualifying"] else "warn"
        print(f"[{flag}] {check['name']}")
    print(f"TIER 0: disqualified={body['disqualified']}")
    return 0 if body["disqualified"] is None else 1


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("tier0", help="serving sanity (runs BEFORE arm-register)")
    p.add_argument("--run-root", required=True, help="the …/e6 run directory")
    p.add_argument("--window", default=DEFAULT_WINDOW, choices=list(WINDOWS))
    p.add_argument("--arm", required=True)
    p.add_argument(
        "--aliases",
        default=None,
        help="the extract engines to read. DEFAULT: `[extraction].endpoints` from km.toml (OI-434, 2026-09-20 — it was the literal km-extract-1,km-extract-2, and that alias is now retired). Resolved when the command RUNS, never when the parser is built: an argparse default that reads config makes every sibling subcommand and --help hostage to it.",
    )
    p.add_argument("--dispatch-url", default=None)
    p.add_argument("--window-tokens", type=int, default=None, help="default: [extraction] toml")
    p.add_argument("--min-decode-tps", type=float, default=None, help="default: [extraction] toml")
    p.set_defaults(func=_cmd_tier0)
