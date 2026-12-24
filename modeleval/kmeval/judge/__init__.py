"""The kmeval judge (DESIGN §7): cached OpenAI-compatible client + canary accuracy."""

from kmeval.judge.canary import (
    MIN_ANSWERED_PCT,
    MIN_KIND_ANSWERED_PCT,
    RELIABLE_LOWER_BOUND,
    judge_canary_accuracy,
)
from kmeval.judge.client import (
    JUDGE_ALIAS,
    JudgeClient,
    JudgeRequest,
    JudgeResult,
    JudgeTransportError,
    cache_key,
    canonical_json,
    extract_json_text,
    judge_from_env,
    served_model_from_model_info,
)

__all__ = [
    "JUDGE_ALIAS",
    "MIN_ANSWERED_PCT",
    "MIN_KIND_ANSWERED_PCT",
    "RELIABLE_LOWER_BOUND",
    "JudgeClient",
    "JudgeRequest",
    "JudgeResult",
    "JudgeTransportError",
    "cache_key",
    "canonical_json",
    "extract_json_text",
    "judge_canary_accuracy",
    "judge_from_env",
    "served_model_from_model_info",
]
