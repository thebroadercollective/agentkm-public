"""Request bodies (pydantic at the boundary). Responses are plain dicts shaped by API-CONTRACT.md."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class LoginIn(BaseModel):
    password: str


class PreflightIn(BaseModel):
    endpoint_url: str = Field(min_length=1)
    candidate_model: str = Field(min_length=1)
    api_key: str = ""


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_name: str = Field(min_length=1)
    quantization: str = Field(min_length=1)
    endpoint_url: str = Field(min_length=1)
    candidate_model: str = Field(min_length=1)
    api_key: str = ""
    suites: list[str] = Field(min_length=1)
    concurrency: int = Field(default=8, ge=1, le=64)
    preflight: dict[str, Any] | None = None
    # NOT in API-CONTRACT v1 (an optional extension): pin a pack per suite instead of the newest installed.
    pack_ids: dict[str, str] | None = None
    # v1.1 C1: preflight-blocked suites the user chose to run anyway (recorded as RUN-ANYWAY deviations).
    run_anyway: list[str] = Field(default_factory=list)
    # NOT in API-CONTRACT v1: TEST-ONLY calibration known-bad arm (DESIGN §11 C3). Recorded as a T-CORRUPT run
    # deviation; the runner forwards a corrupted request (the recorded request stays as km built it).
    test_corruption: Literal["truncate-system", "drop-system", "wrong-chunk"] | None = None


class SaveIn(BaseModel):
    name: str
    description: str = ""
