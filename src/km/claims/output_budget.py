"""The extract engines' per-request output budget: the context window alone (owner ruling R-144-15).

Every generating request to an extract engine (the claims passes and their repair, the unit-indexed relation step)
sends ``max_tokens = context_window_tokens - context_margin_tokens - estimated prompt``, floored at
``max_tokens_per_batch`` and never past the window. There is NO fixed output cap: R-144-15 removed the former
``[extraction].max_output_tokens`` (30720) — "we need to remove the arbitrary 30720 cap".

Why no time-safety cap is needed: the OI-1080 replay's 633 length-cut calls (30,720 tokens each) took 203-263 s at
117-152 tok/s per stream under production load (16 per engine), so the largest window budget at the 98304 window
(window - margin = 90,112 tokens; ~94k tokens of output takes ~620-800 s at those rates) stays far under the
3,700 s gateway timeout (``[extraction].gateway_timeout_s``; the client read timeout stays gateway + 100 s).

A leaf module (no km.claims import) so ``extract`` and ``unit_extract`` share ONE budget rule without a cycle.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def output_ceiling(ext: Mapping[str, Any]) -> int:
    """The largest output budget an extract request can carry: ``window - margin`` (a request with an empty prompt).

    For bounds, cost figures and attestations only — a SENT ``max_tokens`` is always :func:`window_output_budget`
    of the request's own prompt, or prompt + max_tokens would pass the window."""
    return int(ext["context_window_tokens"]) - int(ext["context_margin_tokens"])


#: Slack kept below the window when the budget is recomputed from the ENGINE's own prompt count (a 400's body).
OVERFLOW_RETRY_SLACK = 256


def budget_after_overflow(
    ext: Mapping[str, Any], max_tokens: int, prompt_tokens: int | None
) -> int | None:
    """The ONE retry budget after a context-overflow 400 of a request sent at ``max_tokens`` (s144-outbudget review
    m1/m2: a singleton whose prompt estimate missed by more than the margin). With the engine-reported
    ``prompt_tokens``: ``window - prompt_tokens - OVERFLOW_RETRY_SLACK``; without it: ``max_tokens - margin``. None when
    the result would not be a smaller positive budget (nothing a retry could fix)."""
    window = int(ext["context_window_tokens"])
    margin = int(ext["context_margin_tokens"])
    if prompt_tokens is not None and prompt_tokens > 0:
        budget = window - int(prompt_tokens) - OVERFLOW_RETRY_SLACK
    else:
        budget = int(max_tokens) - margin
    return budget if 0 < budget < int(max_tokens) else None


def passages_prompt_estimate(
    messages: Sequence[Mapping[str, Any]], passages: Sequence[tuple[str, int | None]]
) -> int:
    """A probe's prompt estimate (review m3) for ``messages`` that embed ``passages`` = ``(text, token_count | None)``:
    each passage by its token count when given, else ``len // 2`` for non-Latin text (CJK / Arabic-script / Cyrillic
    tokenise far denser than char/4) or ``len // 4``; every other character of the messages at char/4."""
    total_chars = sum(len(str(m.get("content", ""))) for m in messages)
    passage_chars = 0
    est = 0
    for text, tc in passages:
        passage_chars += len(text)
        if isinstance(tc, int) and not isinstance(tc, bool) and tc > 0:
            est += tc
        elif any(ord(ch) > 0x24F for ch in text):
            est += len(text) // 2
        else:
            est += len(text) // 4
    return est + max(0, total_chars - passage_chars) // 4


def window_output_budget(ext: Mapping[str, Any], est_prompt: int) -> int:
    """``max_tokens`` for an extract request whose prompt is estimated at ``est_prompt`` tokens.

    ``max(max_tokens_per_batch, window - margin - est_prompt)``, then never past the window: the floor must not push
    prompt + max_tokens over ``context_window_tokens`` (vLLM rejects that outright), so a prompt that leaves less than
    the floor gets what fits. A genuine under-estimate that still overflows returns a context-overflow 400, which every
    caller contains (bisect / retry singly). Never below 1."""
    window = int(ext["context_window_tokens"])
    margin = int(ext["context_margin_tokens"])
    budget = max(int(ext["max_tokens_per_batch"]), window - margin - int(est_prompt))
    return max(1, min(budget, window - int(est_prompt)))
