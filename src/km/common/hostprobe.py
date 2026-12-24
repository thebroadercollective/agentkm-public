"""vLLM `/metrics` probe — an independent VERIFIER of the dispatcher's own tally.

NOT a controller. Every request is admitted by km-dispatch, which counts what it let
through; this module only answers "was that count right?". Its two assertions:

    if the tally is right, an engine's `running` never exceeds its cap
    and `vllm:num_requests_waiting` is 0.

It exists because extract fan-out silently ran at K=2 for an entire 125-document walk
while every config file said 4. A tally can drift the same way — a leaked ticket, a client
that never presented, a request we did not issue — and nothing else would say so.

`--max-num-seqs` is enforced PER ENGINE, and that is now the unit on BOTH sides
(OI-102 task 13; owner ruling 2026-08-23, item 4 = A). Two engines on one GPU each at 8 —
16 in flight on that GPU — is the design point, not a breach: they schedule independently
and the session-50 PoC measured the mix at 1.12x of the GPU's solo capacity.

The retired reading summed a GPU's engines and judged that total against ONE number, which
is how cloud-b's accepted `8 km-ocr + 8 km-extract-2` recorded as `running: 16 / ceiling: 8`
(OI-155) — a unit mismatch reported as a breach. `engine_breach` compares each engine's own
running count against its own cap instead.

Where the cap comes from has changed too. `[hosts.ceilings]` is no longer verifier-only
decoration: `km.dispatch.config.load_dispatch` reads it as each engine's DEFAULT CAP (an
explicit `[dispatch.engines].cap` overrides it), so it now shapes admission. `host_ceiling`
below is the ONE resolver both sides use, which is what makes "the number the dispatcher
admitted against" and "the number the probe judged against" the same number by construction.
This module still decides nothing: it reads a different SOURCE OF TRUTH (the engines' own
counters) and answers one question — was our tally right?
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

#: `vllm:num_requests_running{engine="0",model_name="km-extract-2"} 8.0`
#: Anchored on the metric name so `num_requests_waiting_by_reason` — a BREAKDOWN of
#: waiting — cannot be matched and double-counted.
_METRIC_RE = re.compile(
    r"^vllm:num_requests_(?P<kind>running|waiting)\{(?P<labels>[^}]*)\}\s+(?P<value>[0-9.eE+-]+)\s*$"
)
#: `vllm:generation_tokens_total{engine="0",model_name="km-ocr"} 123456.0` — the engine's own
#: generation-token COUNTER (R-122-16 signal 1: "is the engine still generating tokens"). Anchored
#: on the full metric name so its siblings — `vllm:generation_tokens_created` (a timestamp) and the
#: per-request histograms `vllm:request_generation_tokens_*` /
#: `vllm:request_max_num_generation_tokens_*` — cannot be matched.
_GEN_RE = re.compile(
    r"^vllm:generation_tokens_total\{(?P<labels>[^}]*)\}\s+(?P<value>[0-9.eE+-]+)\s*$"
)
_MODEL_RE = re.compile(r'model_name="(?P<model>[^"]+)"')

#: Cap for an engine whose arbitration unit is absent from `[hosts.ceilings]`. A "host" is the
#: arbitration unit — a GPU since the 2026-08-16 gpu-host relocation (logical units
#: `gpu-host-gpu-a`/`-b`), a whole DGX Spark before it. 8 is the owner rule (2026-07-24,
#: reaffirmed per-GPU 2026-08-16) and equals the engines' `--max-num-seqs`: past it vLLM queues,
#: and once it queues a client cannot tell a running request from a waiting one, so no timeout is
#: derivable. Defaulting HIGH would let an un-thought-about engine silently inherit a larger cap —
#: which, now that the dispatcher reads this, would ADMIT more rather than merely over-report.
DEFAULT_HOST_CEILING = 8


@dataclass(frozen=True)
class EngineLoad:
    """One engine's live request counts, as the engine itself reports them."""

    model: str
    running: int
    waiting: int
    #: `vllm:generation_tokens_total` summed per model_name; None when the scrape carried no such
    #: line (a serve without the metric) — never 0, so a reader can say "counter not recorded".
    gen_tokens_total: int | None = None
    #: OI-656: every alias configured on this engine's base URL when more than one is (the
    #: keyed alias included, sorted); () when the engine has one alias. Report context only.
    shares_engine_with: tuple[str, ...] = ()


def parse_vllm_metrics(text: str) -> dict[str, EngineLoad]:
    """Parse a Prometheus exposition into {model_name: EngineLoad}.

    Tolerant by construction: unparseable input yields an empty dict, never an
    exception — a verifier must not be able to fail anything.
    """
    running: dict[str, int] = {}
    waiting: dict[str, int] = {}
    gen: dict[str, int] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = _METRIC_RE.match(line)
        if not m:
            g = _GEN_RE.match(line)
            gm = _MODEL_RE.search(g.group("labels")) if g else None
            if g and gm:
                try:
                    gv = int(float(g.group("value")))
                except ValueError:
                    continue
                # A counter: engine indices of one model (engine="0", "1", …) SUM.
                gen[gm.group("model")] = gen.get(gm.group("model"), 0) + gv
            continue
        lm = _MODEL_RE.search(m.group("labels"))
        if not lm:
            continue
        try:
            value = int(float(m.group("value")))
        except ValueError:
            continue
        # OI-613: a data-parallel serve exposes one gauge row per `engine=` index under one
        # model_name; the engine's load is their SUM (assigning kept only the last index).
        bucket = running if m.group("kind") == "running" else waiting
        bucket[lm.group("model")] = bucket.get(lm.group("model"), 0) + value
    return {
        model: EngineLoad(
            model=model,
            running=running.get(model, 0),
            waiting=waiting.get(model, 0),
            gen_tokens_total=gen.get(model),
        )
        for model in set(running) | set(waiting)
    }


def probe_engines(
    urls: Mapping[str, str],
    *,
    client: httpx.Client,
    timeout_s: float = 5.0,
    prefer: Collection[str] | None = None,
) -> dict[str, EngineLoad]:
    """Scrape `/metrics` for each endpoint alias -> base URL.

    An engine that is unreachable, slow, or returns a non-200 is OMITTED from the result
    and logged at DEBUG. It never raises: during the retrieval phase most ingestion
    engines are legitimately down, and a probe must not turn that into an error.

    ONE ENGINE, ONE ROW (OI-656). The base URL is the engine: two aliases configured on the
    same base (R-130-20: both phase aliases of an embed family reach one gpu-node-3 engine, served
    as `km-embed-text` / `km-embed-visual`) are scraped ONCE and, when the scrape names neither
    alias, the engine's load is keyed to ONE of them — the alias in `prefer` (the caller passes
    the aliases the dispatcher admits against, so that alias's cap judges it), else the first by
    name — with the folded aliases recorded in `EngineLoad.shares_engine_with`. Before this the
    sum-all fallback keyed the one engine under both aliases and its unit's load read 2x.
    """
    preferred = set(prefer or ())
    # Scrape each distinct base once; group the aliases that share it.
    by_base: dict[str, list[str]] = {}
    for alias, base in urls.items():
        by_base.setdefault(base.rstrip("/"), []).append(alias)
    out: dict[str, EngineLoad] = {}
    for base, aliases in by_base.items():
        try:
            resp = client.get(f"{base}/metrics", timeout=timeout_s)
            resp.raise_for_status()
        except Exception:
            log.debug("hostprobe: %s (%s) unreachable", aliases, base, exc_info=True)
            continue
        parsed = parse_vllm_metrics(resp.text)
        if not parsed:
            continue
        # Keying (revised at the 2026-08-16 retrieval bring-up, review F1): the two phase
        # sets SHARE ports on gpu-host (ingestion km-extract-1 and retrieval km-generate are
        # both :8000, the embeds both :8002/:8003), so a scrape under one alias can reach
        # the OTHER phase's live engine. Blindly summing under the scraped alias then
        # counts one engine twice per GPU — the breach flag would false-alarm at real
        # km-generate concurrency 5 (2×5 > 8) and pollute every host_probe.run ref
        # written under load. Rules, in order:
        #   1. The scrape's model_name IS this alias -> key that engine's load to it.
        #   2. The scrape names some OTHER configured alias -> this alias's engine is not
        #      what answered (shared-port cross-phase hit) -> OMIT this alias entirely.
        #   3. No configured alias appears (cloud engines serve a filesystem path as
        #      model_name, R15; R-130-20 embeds serve a name that is no alias) -> the sum-all
        #      fallback, keyed to ONE alias of this base (OI-656), never to each of them.
        fallback: list[str] = []
        for alias in aliases:
            if alias in parsed:
                load = parsed[alias]
                out[alias] = EngineLoad(
                    model=alias,
                    running=load.running,
                    waiting=load.waiting,
                    gen_tokens_total=load.gen_tokens_total,
                )
            elif any(name in urls for name in parsed):
                log.debug(
                    "hostprobe: %s (%s) answered as %s — shared-port cross-phase scrape, omitted",
                    alias,
                    base,
                    sorted(parsed),
                )
            else:
                fallback.append(alias)
        if not fallback:
            continue
        ordered = sorted(fallback)
        keyed = next((a for a in ordered if a in preferred), ordered[0])
        if len(ordered) > 1:
            log.debug(
                "hostprobe: %s share one engine at %s (answered as %s) — keyed once, to %s",
                ordered,
                base,
                sorted(parsed),
                keyed,
            )
        gens = [
            load.gen_tokens_total for load in parsed.values() if load.gen_tokens_total is not None
        ]
        out[keyed] = EngineLoad(
            model=keyed,
            running=sum(load.running for load in parsed.values()),
            waiting=sum(load.waiting for load in parsed.values()),
            gen_tokens_total=sum(gens) if gens else None,
            shares_engine_with=tuple(ordered) if len(ordered) > 1 else (),
        )
    return out


def host_ceiling(
    host: str,
    ceilings: Mapping[str, object] | None,
    *,
    default: int = DEFAULT_HOST_CEILING,
) -> int:
    """Per-ENGINE cap for an engine on arbitration unit `host`, from `[hosts.ceilings]`.

    The accepted posture (owner, 2026-08-16, gpu-host relocation; per-engine since the
    2026-08-23 dispatcher ruling): every engine carries 8, so a two-engine GPU carries 16 in
    flight. Historical postures the mechanism also served: Sparks at 8, cloud hosts at 16.

    TOTAL by construction: a missing, non-numeric, or non-positive entry degrades to the
    default rather than raising. That mattered when this only shaped a report; it matters MORE
    now that `load_dispatch` resolves the dispatcher's default cap through it — a typo must
    cost accuracy, never the ability to admit work at all.
    """
    if not ceilings:
        return default
    raw = ceilings.get(host)
    if isinstance(raw, bool) or raw is None:
        return default
    try:
        value = int(raw)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return default
    if isinstance(raw, float) and value != raw:
        return default
    return value if value > 0 else default


def engine_breach(loads: Mapping[str, EngineLoad], caps: Mapping[str, int]) -> list[str]:
    """The engines whose OWN running count exceeds their OWN cap, sorted.

    The unit is the engine because `--max-num-seqs` is: summing a GPU's engines and judging
    that total was the OI-155 false breach (an accepted `8 + 8` filed as `16 > 8`). Nothing
    here sums.

    Strictly greater-than: sitting AT the cap is the operating point the dispatcher aims for,
    not an overshoot. An engine with no cap — a retrieval alias scraped while
    `[system].phase = ingestion`, say — is NOT judged: `load_dispatch` did not admit against
    it, so there is no number of ours to be wrong. A verifier that invented one would alert on
    a value nobody chose. An explicit cap of 0 reads the same way — unjudgeable by design, not
    "everything is a breach": 0 is what a caller passes for "no admission number here".
    """
    breached = []
    for alias, load in loads.items():
        cap = caps.get(alias) or 0
        if cap > 0 and load.running > cap:
            breached.append(alias)
    return sorted(breached)


def sustained_breach(history: list[int], *, min_consecutive: int) -> bool:
    """True when the LAST `min_consecutive` samples are all non-zero.

    A single non-zero `waiting` sample is EXPECTED: the width model is self-limiting,
    not exact, so brief overshoot is accepted by design (Rev 3 §4.2). Alerting on one
    sample would be noise by construction. Only a sustained breach means the model is
    actually wrong.
    """
    if min_consecutive <= 0 or len(history) < min_consecutive:
        return False
    return all(v > 0 for v in history[-min_consecutive:])
