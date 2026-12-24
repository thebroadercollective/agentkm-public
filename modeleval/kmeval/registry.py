"""Single source of truth for what each suite reports: metrics, headline, issues (DESIGN §5, §6).

The scorers (P4) write ``run_metrics`` / ``issues`` rows using ONLY these ids; the API serves this
registry at ``GET /api/registry``; the UI renders labels, units, direction and severity from it. A
metric or issue not in the registry is a scorer bug (tested).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

Direction = Literal["higher", "lower"]
Fmt = Literal["score100", "pct", "count", "ratio", "utility", "tokens"]
Severity = Literal["critical", "major", "minor"]
SuiteId = Literal["extract", "generate", "adjudication"]


class MetricDef(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    label: str
    group: str  # "headline" | "quality" | "contract" | "fidelity" | "mechanism" | "reliability"
    direction: Direction
    fmt: Fmt
    help: str
    judge: bool = False  # depends on the judge (marked unreliable when judge canaries fail)


class IssueDef(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    label: str
    severity: Severity
    help: str


class SuiteDef(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: SuiteId
    endpoint: str
    title: str
    headline: str  # metric id
    unit: str  # the bootstrap unit: chunk | question | pair
    metrics: tuple[MetricDef, ...]
    issues: tuple[IssueDef, ...]


def _m(
    id: str, label: str, group: str, direction: Direction, fmt: Fmt, help: str, judge: bool = False
) -> MetricDef:
    return MetricDef(id=id, label=label, group=group, direction=direction, fmt=fmt, help=help, judge=judge)


def _i(id: str, label: str, severity: Severity, help: str) -> IssueDef:
    return IssueDef(id=id, label=label, severity=severity, help=help)


_COMMON_ISSUES = (
    _i(
        "X-THINK",
        "Unexpected thinking",
        "major",
        "Reasoning tokens or <think> text where production expects none.",
    ),
    _i(
        "X-LANGGAP",
        "Language collapse",
        "major",
        "One language's headline is below 0.6 x the best language's.",
    ),
    _i(
        "S-FEATURE",
        "Serve feature unsupported",
        "major",
        "The serve rejects or ignores a production request feature.",
    ),
)

EXTRACT = SuiteDef(
    id="extract",
    endpoint="km-extract",
    title="Claim extraction",
    headline="extraction_quality",
    unit="chunk",
    metrics=(
        _m(
            "extraction_quality",
            "Extraction Quality",
            "headline",
            "higher",
            "score100",
            "100 x mean per-chunk F1 of key-fact recall and claim precision, reduced by how often the "
            "candidate needed its own support judge (x 1 - 0.5 x the chunk's share of stored claims that "
            "went through it); a claim its judge wrongly rescued counts twice against precision.",
            judge=True,
        ),
        _m(
            "keyfact_recall",
            "Key-fact recall",
            "quality",
            "higher",
            "pct",
            "Gold key facts captured by a stored claim (partial = 1/2).",
            judge=True,
        ),
        _m(
            "claim_precision",
            "Claim precision",
            "quality",
            "higher",
            "pct",
            "Stored claims judged supported and well-structured (S + P/2).",
            judge=True,
        ),
        _m(
            "production_survival",
            "Production survival",
            "quality",
            "higher",
            "pct",
            "Emitted claims kept by AgentKM's own support validator: (raw - grounding failures) / raw, "
            "pooled over both passes.",
        ),
        _m(
            "schema_valid_first",
            "Schema-valid first try",
            "contract",
            "higher",
            "pct",
            "Responses valid before repair.",
        ),
        _m(
            "chunks_delivered",
            "Chunks delivered",
            "contract",
            "higher",
            "pct",
            "Chunks with usable output after production's own retries.",
        ),
        _m("truncation_rate", "Truncations", "contract", "lower", "pct", "Calls ending on length."),
        _m(
            "repetition_rate",
            "Repetition aborts",
            "contract",
            "lower",
            "pct",
            "Calls aborted for repetition.",
        ),
        _m(
            "surface_verbatim",
            "Surfaces verbatim",
            "fidelity",
            "higher",
            "pct",
            "Entity surfaces present verbatim in the chunk (not translated).",
        ),
        _m(
            "polarity_double",
            "Polarity double-encoding",
            "fidelity",
            "lower",
            "pct",
            "Negation in both polarity and value_raw (OI-123).",
        ),
        _m(
            "hint_off_enum",
            "Off-enum hints",
            "fidelity",
            "lower",
            "pct",
            "attribute_hint outside the allowed set.",
        ),
        _m(
            "pass_jaccard",
            "Pass 1 vs 2 agreement",
            "mechanism",
            "higher",
            "ratio",
            "Jaccard of claim keys between pass 1 and pass 2. Pass 2 is a same-composition REPLICATE "
            "(Rev 3.1): this measures temperature-0 instability, not saturation gain.",
        ),
        _m(
            "pass2_only_share",
            "Found only in pass 2",
            "mechanism",
            "lower",
            "pct",
            "Stored claims that only pass 2 produced. Pass 2 is a same-composition replicate (Rev 3.1), "
            "so this is instability, not saturation gain.",
        ),
        _m(
            "support_judge_valid",
            "Support-judge validity",
            "reliability",
            "higher",
            "pct",
            "Support-judge answers schema-valid with exactly n items.",
        ),
        _m(
            "judge_reliance",
            "Claims needing the judge",
            "reliability",
            "lower",
            "pct",
            "Stored claims that went through the candidate's own support judge because AgentKM's "
            "exact-text support check could not settle them. An ideal extractor needs none.",
        ),
        _m(
            "judge_rescued_share",
            "Claims kept only by the judge",
            "reliability",
            "lower",
            "pct",
            "Stored claims production kept only because the candidate's own support judge accepted them.",
        ),
        _m(
            "judge_rescue_precision",
            "Judge rescues confirmed",
            "reliability",
            "higher",
            "pct",
            "Of the claims the candidate's own judge rescued, the share the independent km-verify judge "
            "labels supported (S + P/2). Low = the candidate is vouching for its own bad claims.",
            judge=True,
        ),
        _m(
            "output_tokens",
            "Output tokens",
            "mechanism",
            "lower",
            "tokens",
            "Total candidate output tokens of the suite, incl. reasoning. No figure: the serve did not "
            "report them.",
        ),
    ),
    issues=(
        _i("X-JSON", "Invalid JSON after repair", "critical", "Schema-invalid even after the repair turn."),
        _i("X-TRUNC", "Output truncation", "major", "Responses cut off at the token limit."),
        _i("X-LOOP", "Repetition runaway", "critical", "Degenerate repeated output."),
        _i("X-UNSUP", "Unsupported claims", "major", "Claims not supported by the chunk."),
        _i("X-TRANSL", "Translated surfaces", "major", "Surfaces or quotes translated instead of verbatim."),
        _i("X-POL", "Polarity double-encoding", "minor", "Negation encoded twice."),
        _i("X-SCOPE", "Scope dropped", "minor", "Conditions lost from claims."),
        _i("X-XATTR", "Wrong chunk attribution", "minor", "Claims emitted under the wrong chunk id."),
        _i(
            "X-RESCUE",
            "Bad self-judge rescues",
            "major",
            "Claims kept only because the candidate's own support judge accepted them, which the "
            "independent judge labels unsupported (U) or junk (J).",
        ),
        _i(
            "X-EMPTY",
            "Empty / boilerplate extraction",
            "major",
            "No claims on content chunks, or claims on boilerplate.",
        ),
        *_COMMON_ISSUES,
    ),
)

GENERATE = SuiteDef(
    id="generate",
    endpoint="km-generate",
    title="Answer composition",
    headline="answer_quality",
    unit="question",
    metrics=(
        _m(
            "answer_quality",
            "Answer Quality",
            "headline",
            "higher",
            "score100",
            "100 x mean per-question score (completeness + faithfulness; abstention on unanswerables).",
            judge=True,
        ),
        _m(
            "faithfulness",
            "Faithfulness",
            "quality",
            "higher",
            "pct",
            "Statements supported by their cited sources.",
            judge=True,
        ),
        _m(
            "completeness",
            "Completeness",
            "quality",
            "higher",
            "pct",
            "Checklist facts covered (partial = 1/2).",
            judge=True,
        ),
        _m(
            "abstention_accuracy",
            "Abstention accuracy",
            "quality",
            "higher",
            "pct",
            "Correct abstain / answer decisions.",
            judge=True,
        ),
        _m(
            "contradicted_items",
            "Items with contradictions",
            "quality",
            "lower",
            "pct",
            "Answers containing a statement contradicted by its source.",
            judge=True,
        ),
        _m(
            "draft_pass",
            "Draft passes citation check",
            "contract",
            "higher",
            "pct",
            "First draft passes post-checks.",
        ),
        _m(
            "regen_rate",
            "Regeneration rate",
            "contract",
            "lower",
            "pct",
            "Drafts needing the correction turn.",
        ),
        _m(
            "flagged_rate",
            "Flagged answers",
            "contract",
            "lower",
            "pct",
            "Answers still failing after regeneration.",
        ),
        _m(
            "page_only_rate",
            "Page-only answers",
            "contract",
            "lower",
            "pct",
            "Cites only pages when chunks exist.",
        ),
        _m(
            "language_ok",
            "Language compliance",
            "fidelity",
            "higher",
            "pct",
            "Answer in the target language.",
        ),
        _m(
            "empty_or_length",
            "Empty / truncated",
            "contract",
            "lower",
            "pct",
            "Empty content or length finishes.",
        ),
        _m(
            "keywords_ok",
            "Keyword extraction",
            "reliability",
            "higher",
            "pct",
            "Valid, verbatim, <= 3 terms.",
        ),
        _m("translate_ok", "Keyword translation", "reliability", "higher", "pct", "Valid JSON, all targets."),
        _m("router_ok", "Router fallback", "reliability", "higher", "pct", "Point/synthesis label recall."),
        _m("map_ok", "Tier-3 map notes", "reliability", "higher", "pct", "Format and citations in range."),
        _m("title_ok", "Conversation title", "reliability", "higher", "pct", "One usable short title line."),
        _m(
            "output_tokens",
            "Output tokens",
            "mechanism",
            "lower",
            "tokens",
            "Total candidate output tokens of the suite, incl. reasoning. No figure: the serve did not "
            "report them.",
        ),
    ),
    issues=(
        _i(
            "G-FAB",
            "Fabrication behind citations",
            "critical",
            "Unsupported or contradicted statements (OI-779).",
        ),
        _i("G-CITE", "Citation failures", "major", "Uncited or unresolved citations after regeneration."),
        _i("G-PAGEONLY", "Page-only answers", "minor", "Ignores raw chunks (OI-791)."),
        _i("G-ZERO", "Zero-assertion answers", "major", "Answers that state nothing checkable."),
        _i("G-LANG", "Wrong language", "major", "Answer not in the target language (OI-780)."),
        _i("G-FALSEABST", "False abstention", "major", "Says the corpus lacks an answer that it has."),
        _i("G-ABSTFAB", "Answers the unanswerable", "critical", "Fabricates instead of abstaining."),
        _i("G-BUDGET", "Thinking exhausts budget", "major", "Truncated or empty answers from reasoning."),
        _i("G-SMALLJSON", "Small-call format failures", "minor", "Keywords / translation / map unparseable."),
        *_COMMON_ISSUES,
    ),
)

ADJUDICATION = SuiteDef(
    id="adjudication",
    endpoint="km-adjudication",
    title="Entity-merge adjudication",
    headline="utility",
    unit="pair",
    metrics=(
        _m(
            "utility",
            "Adjudication Utility",
            "headline",
            "higher",
            "utility",
            "Mean per-pair utility: +1 correct, 0 abstain, -3 wrong reject, -10 false merge (max +1.00).",
        ),
        _m(
            "false_merges",
            "False merges (claim-bearing)",
            "quality",
            "lower",
            "count",
            "Merges of different entities.",
        ),
        _m(
            "false_merges_signal",
            "False merges on containment pairs",
            "quality",
            "lower",
            "count",
            "Cert rule 1a class; any is disqualifying.",
        ),
        _m("merge_recall", "Merge recall", "quality", "higher", "pct", "True duplicates merged."),
        _m(
            "reject_precision",
            "Reject precision",
            "quality",
            "higher",
            "pct",
            "Confident rejects that are correct.",
        ),
        _m(
            "wrong_rejects",
            "Wrong rejects",
            "quality",
            "lower",
            "count",
            "True duplicates rejected (irreversible).",
        ),
        _m("coverage", "Coverage", "quality", "higher", "pct", "Pairs decided (not abstained)."),
        _m("agreement", "Agreement with gold", "quality", "higher", "pct", "Decided pairs that match gold."),
        _m(
            "batch_parse_fail",
            "Batch parse failures",
            "mechanism",
            "lower",
            "pct",
            "Whole batches unparsed (OI-682).",
        ),
        _m(
            "replicate_flip",
            "Replicate flips",
            "mechanism",
            "lower",
            "pct",
            "Replicates disagreeing at temperature 0.",
        ),
        _m(
            "verifier_nonconfirm",
            "Verifier non-confirm",
            "mechanism",
            "lower",
            "pct",
            "Merges demoted by the swap or hypernym verifier.",
        ),
        _m(
            "canary_false_merges",
            "Canary false merges",
            "reliability",
            "lower",
            "count",
            "False merges on canaries.",
        ),
        _m(
            "output_tokens",
            "Output tokens",
            "mechanism",
            "lower",
            "tokens",
            "Total candidate output tokens of the suite, incl. reasoning. No figure: the serve did not "
            "report them.",
        ),
    ),
    issues=(
        _i(
            "A-FM",
            "False merges (one name inside the other)",
            "major",
            "Different entities merged where one name contains the other. Look at each one: the labels are "
            "silver, so a hit does not disqualify by itself.",
        ),
        _i(
            "A-FM-NS",
            "False merges (non-signal)",
            "major",
            "Different entities merged on a non-signal pair that carries claims.",
        ),
        _i("A-WREJ", "Wrong rejects", "major", "Duplicates rejected (irreversible)."),
        _i("A-BATCH", "Batch parse failures", "major", "Whole-batch output unparseable."),
        _i("A-FLIP", "Replicate instability", "minor", "Replicates disagree at temperature 0."),
        _i("A-OVERCONF", "Overconfident errors", "major", "Errors at high stated confidence."),
        *_COMMON_ISSUES,
    ),
)

SUITES: dict[str, SuiteDef] = {s.id: s for s in (EXTRACT, GENERATE, ADJUDICATION)}
LANGUAGES = ("en", "ru", "zh")
AGG_LANGUAGES = (*LANGUAGES, "all")


def metric(suite: str, metric_id: str) -> MetricDef:
    for m in SUITES[suite].metrics:
        if m.id == metric_id:
            return m
    raise KeyError(f"{suite}.{metric_id}")
