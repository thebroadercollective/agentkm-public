"""The LLM CONFIRM of the cross-script bridge (session 113 lane L-BR row 3; owner ruling R-113-4; READING INSTRUMENT).

For one (question, phrase, candidate entity) the served generator (km-generate) answers a CLOSED question — does the phrase
refer to THIS specific real-world entity — as a JSON object {"verdict": "same" | "different" | "unsure"}. Anything that is
not exactly one of the three parses as "unsure" (counted by the caller). The verdict is a closed enum: model output is never
compared to any string by equality (OI-487).

NOT WIRED into /ask (owner ruling R-113-7 on D-BR-3: the online two-phase shape W1 is built only after a POSITIVE labelled
reading). The point path runs the bridge inside one REPEATABLE READ transaction and never holds a transaction across a model
call (km.retrieval.hybrid), so this module is called BETWEEN transactions by the offline reader
(scripts/s113/br/bridge_reach.py) and by the DEV runner.

Every call: km.common.llm's generate with thinking_kwargs(False) stated explicitly (OI-407; registered in
tests/unit/test_thinking_default_pin.py), the gateway response cache busted (OI-57), temperature 0.0 and a pinned seed
(Fable plan r1 fold 7). The prompt is a versioned file under prompts/retrieval/ resolved through the km.common.prompts role
``kg_bridge_confirm`` (per served model; id + sha recorded by the caller in every run log).
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from km.common.llm import thinking_kwargs
from km.pus.scope import bind_request_scope

__all__ = [
    "ROLE",
    "VERDICTS",
    "ConfirmPair",
    "ConfirmResult",
    "confirm_one",
    "confirm_pairs",
    "parse_verdict",
    "render",
]

ROLE = "kg_bridge_confirm"
VERDICTS = ("same", "different", "unsure")
MAX_ALIASES = 5
MAX_DESCRIPTION_CHARS = 600
_NO_CACHE = {"cache": {"no-cache": True}}
_OBJ = re.compile(r"\{[^{}]*\}")


@dataclass(frozen=True)
class ConfirmPair:
    key: str  # the caller's opaque id for the pair (never sent to the model)
    question: str
    phrase: str
    entity_name: str
    aliases: tuple[str, ...] = ()
    entity_type: str = ""
    description: str = ""


@dataclass(frozen=True)
class ConfirmResult:
    key: str
    verdict: str  # one of VERDICTS
    parsed: bool  # False when the reply was not exactly one closed verdict object (verdict then "unsure")
    ms: float


def render(prompt_text: str, pair: ConfirmPair) -> str:
    """Fill the prompt's <<TOKENS>>. Aliases: at most MAX_ALIASES, the canonical name excluded; description truncated."""
    aliases = [a for a in pair.aliases if a.casefold() != pair.entity_name.casefold()][:MAX_ALIASES]
    desc = (pair.description or "").strip()
    if len(desc) > MAX_DESCRIPTION_CHARS:
        desc = desc[:MAX_DESCRIPTION_CHARS].rstrip() + " ..."
    out = prompt_text
    for tok, val in (
        ("<<QUESTION>>", pair.question),
        ("<<PHRASE>>", pair.phrase),
        ("<<ENTITY_NAME>>", pair.entity_name),
        ("<<ALIASES>>", "; ".join(aliases) if aliases else "(none)"),
        ("<<ENTITY_TYPE>>", pair.entity_type or "(unknown)"),
        ("<<DESCRIPTION>>", desc or "(none)"),
    ):
        out = out.replace(tok, val)
    return out


def parse_verdict(text: str) -> tuple[str, bool]:
    """(verdict, parsed). Parsed iff the reply holds exactly ONE JSON object whose only key "verdict" is a closed value."""
    objs = _OBJ.findall(text or "")
    if len(objs) != 1:
        return "unsure", False
    try:
        d = json.loads(objs[0])
    except ValueError:
        return "unsure", False
    if not isinstance(d, dict) or set(d) != {"verdict"} or d["verdict"] not in VERDICTS:
        return "unsure", False
    return d["verdict"], True


def confirm_one(
    llm, prompt_text: str, pair: ConfirmPair, *, model: str = "km-generate", seed: int = 0
) -> ConfirmResult:
    t0 = time.perf_counter()
    reply = llm.generate(
        [{"role": "user", "content": render(prompt_text, pair)}],
        model=model,
        max_tokens=32,
        temperature=0.0,
        extra_body={**_NO_CACHE, **thinking_kwargs(False), "seed": seed},
    )
    verdict, parsed = parse_verdict(reply)
    return ConfirmResult(pair.key, verdict, parsed, (time.perf_counter() - t0) * 1000.0)


def confirm_pairs(
    llm,
    prompt_text: str,
    pairs: Sequence[ConfirmPair],
    *,
    width: int,
    model: str = "km-generate",
    seed: int = 0,
    stats: dict | None = None,
) -> list[ConfirmResult]:
    """Confirm every pair, fanned out at ``width`` (the caller's resolve_fanout_width k — OI-390), results in INPUT
    order. ``stats`` (optional) receives the peak in-flight count and the call count for the run log."""
    if width < 1:
        raise ValueError(f"width must be >= 1, got {width}")
    lock = threading.Lock()
    st = {"inflight": 0, "peak": 0, "calls": 0}

    def one(p: ConfirmPair) -> ConfirmResult:
        with lock:
            st["inflight"] += 1
            st["peak"] = max(st["peak"], st["inflight"])
        try:
            return confirm_one(llm, prompt_text, p, model=model, seed=seed)
        finally:
            with lock:
                st["inflight"] -= 1
                st["calls"] += 1

    if not pairs:
        out: list[ConfirmResult] = []
    else:
        # PUS-P4-H1: a pool thread starts in an empty context; bound, it runs under the caller's request plane and
        # store (on the corpus the wrap returns ``one`` itself).
        with ThreadPoolExecutor(max_workers=min(width, len(pairs))) as ex:
            out = list(ex.map(bind_request_scope(one), pairs))
    if stats is not None:
        stats.update(peak_inflight=st["peak"], calls=st["calls"], width=width)
    return out
