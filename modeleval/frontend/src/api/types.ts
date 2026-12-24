// Typed mirror of modeleval/API-CONTRACT.md (v1, controller-owned) and kmeval/registry.py.
// The UI never invents a metric or an issue: every label, unit, direction and severity is read
// from the registry the server returns (GET /api/registry).

export type SuiteId = "extract" | "generate" | "adjudication";
export type Lang = "en" | "ru" | "zh";
export type AggLang = Lang | "all";
export type Direction = "higher" | "lower";
export type Fmt = "score100" | "pct" | "count" | "ratio" | "utility" | "tokens";
export type Severity = "critical" | "major" | "minor";

export const SUITE_ORDER: SuiteId[] = ["extract", "generate", "adjudication"];
export const LANGS: Lang[] = ["en", "ru", "zh"];
export const AGG_LANGS: AggLang[] = ["en", "ru", "zh", "all"];

export interface MetricDef {
  id: string;
  label: string;
  group: string;
  direction: Direction;
  fmt: Fmt;
  help: string;
  judge: boolean;
}

export interface IssueDef {
  id: string;
  label: string;
  severity: Severity;
  help: string;
}

export interface SuiteDef {
  id: SuiteId;
  endpoint: string;
  title: string;
  headline: string;
  unit: string;
  metrics: MetricDef[];
  issues: IssueDef[];
}

export interface Registry {
  suites: Record<SuiteId, SuiteDef>;
  languages: Lang[];
}

// ---------------------------------------------------------------- packs

export interface Deviation {
  id: string;
  /** RUN-ANYWAY rows carry the suite they apply to (v1.1 C1). */
  suite?: SuiteId | null;
  title: string;
  key?: string | null;
  production?: string | null;
  kmeval?: string | null;
  reason: string;
}

export interface JudgeSpec {
  model: string;
  prompt_sha256: string;
  rubric_sha256: string;
  locality: string;
}

export interface PackSummary {
  pack_id: string;
  suite: SuiteId;
  version: number;
  km_sha: string;
  /** Later AgentKM versions under which this pack asks and scores the same (absent on old servers). */
  also_km_shas?: string[];
  /** "<lang>/<topic>/<family>" -> n; "-" stands for a missing axis. */
  counts: Record<string, number>;
  deviations: Deviation[];
  budget_output_tokens: number;
  calibration: Record<string, unknown>;
  judge: JudgeSpec | null;
  installed_at: number;
  /** The pack a new run of its suite uses (packs of earlier AgentKM versions stay installed for reading). */
  default: boolean;
}

export type PackManifest = PackSummary & Record<string, unknown>;

// ---------------------------------------------------------------- preflight

export type CheckStatus = "ok" | "warn" | "fail" | "unknown";

export interface PreflightCheck {
  id: string;
  label: string;
  status: CheckStatus;
  detail: string;
  blocks: SuiteId[];
}

export interface PreflightReport {
  root: string | null;
  max_model_len: number | null;
  checks: PreflightCheck[];
  proposed_deviations: Deviation[];
}

export interface PreflightRequest {
  endpoint_url: string;
  candidate_model: string;
  api_key: string;
}

// ---------------------------------------------------------------- runs

export type RunStatus =
  | "queued"
  | "running"
  | "paused"
  | "scoring"
  | "complete"
  | "failed"
  | "cancelled";

export const ACTIVE_STATUSES: RunStatus[] = ["queued", "running", "paused", "scoring"];

export interface Headline {
  value: number;
  ci_lo: number;
  ci_hi: number;
  disqualified: boolean;
}

export interface RunSummary {
  id: string;
  created_at: number;
  status: RunStatus;
  model_name: string;
  quantization: string;
  candidate_model: string;
  suites: SuiteId[];
  pack_ids: Partial<Record<SuiteId, string>>;
  km_sha: string;
  saved: boolean;
  name: string | null;
  description: string | null;
  headline: Partial<Record<SuiteId, Headline>> | null;
}

export interface ScoringRef {
  id: string;
  judge_id: string | null;
  scorer_version: string;
  created_at: number;
  current: boolean;
}

export interface RunDetail extends RunSummary {
  preflight: PreflightReport | null;
  /** v1.3: why a failed run stopped (the runner's runs.error); null otherwise or on older servers. */
  error?: string | null;
  deviations: Deviation[];
  scorings: ScoringRef[];
}

export interface CreateRunRequest {
  model_name: string;
  quantization: string;
  endpoint_url: string;
  candidate_model: string;
  api_key: string;
  suites: SuiteId[];
  concurrency?: number;
  preflight?: PreflightReport;
  /** v1.1 C1: preflight-blocked suites the user chose to run anyway (recorded as RUN-ANYWAY). */
  run_anyway?: SuiteId[];
}

export type Stage = "preflight" | "generate" | "score" | "judge" | "summarise" | "done";
export const STAGES: Exclude<Stage, "done">[] = [
  "preflight",
  "generate",
  "score",
  "judge",
  "summarise",
];

export type SuiteStatus = "pending" | "running" | "done" | "failed" | "skipped";

export interface SuiteProgress {
  /** v1.1 C7 (absent on old servers). */
  status?: SuiteStatus;
  stage: Stage;
  done: number;
  total: number;
  out_tokens: number;
  plan_tokens: number;
  issues: Record<string, number>;
  last_error?: string | null;
  /** Live per-call counters (finished / in flight) and the age of the oldest in-flight call, in seconds. */
  calls_done?: number;
  calls_running?: number;
  /** Answered calls whose serve reported no token count (absent on old servers). */
  calls_uncounted?: number;
  oldest_running_s?: number | null;
  /** Seconds of generation left; null until enough items are done for a reasonable estimate. */
  eta_s?: number | null;
}

export interface QueuedBehind {
  id: string;
  model_name: string;
  name?: string | null;
  status: RunStatus;
}

export interface Progress {
  status: RunStatus;
  /** v1.3: the run-level error of a failed run, else null. */
  error?: string | null;
  /** v1.5: while queued, the run on the same host:port and model that this run waits for, else null. */
  queued_behind?: QueuedBehind | null;
  suites: Partial<Record<SuiteId, SuiteProgress>>;
  elapsed_s: number;
  log_tail: string[];
}

// ---------------------------------------------------------------- results

export interface CanaryResult {
  acc: number;
  lo: number;
  hi: number;
  /** Canaries the judge gave a judgement on. */
  n: number;
  reliable: boolean;
  /** v1.6: canaries without a judgement, of `asked`; null = not counted (an older scoring). */
  unanswered?: number | null;
  asked?: number | null;
  /** v1.6: planted-defect kinds the judge mostly left unanswered. */
  short_kinds?: string[];
}

/** v1.6: units with a score, of all units of the suite. */
export interface UnitCount {
  judged: number;
  total: number;
}

export interface Cell {
  value: number | null;
  ci_lo: number | null;
  ci_hi: number | null;
  n: number;
}

export interface IssueResult {
  issue_id: string;
  severity: Severity;
  count: number;
  rates: Partial<Record<AggLang, number>>;
  examples: string[];
}

export type Trust = "human-gold" | "silver" | "synthetic" | "mixed";

export interface SuiteResult {
  headline: { value: number; ci_lo: number; ci_hi: number; mdd?: number | null; noise_floor?: number | null; noise_floor_provisional?: boolean };
  disqualifiers: string[];
  metrics: Record<string, Partial<Record<AggLang, Cell>>>;
  issues: IssueResult[];
  trust: Partial<Record<Lang, Trust>>;
  deviations: Deviation[];
  /** v1.6: null for a suite without a judge. */
  units?: Partial<Record<AggLang, UnitCount>> | null;
}

export interface Results {
  scoring: {
    id: string;
    judge_id: string | null;
    judge_locality: string | null;
    scorer_version: string;
    judge_canary: Partial<Record<SuiteId, CanaryResult>>;
    /** v1.2: per suite, how many served models other than the judge id answered during scoring. */
    judge_drift?: Partial<Record<SuiteId, number>>;
  };
  suites: Partial<Record<SuiteId, SuiteResult>>;
}

export interface ItemRow {
  unit_id: string;
  item_id: string;
  language: Lang;
  topic: string | null;
  family: string | null;
  score: number | null;
  issues: string[];
}

export interface ItemQuery {
  suite: SuiteId;
  language?: string;
  topic?: string;
  family?: string;
  issue?: string;
  page?: number;
  page_size?: number;
  /** A scoring id or "current" (the server default). */
  scoring?: string;
}

/** API-CONTRACT v1.1 C5: one page of item rows. */
export interface ItemPage {
  items: ItemRow[];
  total: number;
  page: number;
  page_size: number;
}

export interface CallRecord {
  step: string;
  seq: number;
  request: unknown;
  response: unknown;
  usage: unknown;
  finish_reason: string | null;
}

export interface ItemDetail {
  input: Record<string, unknown>;
  calls: CallRecord[];
  delivered: Record<string, unknown>;
  judge: Record<string, unknown>;
  metrics: Record<string, unknown>;
  score: number | null;
}

// ---------------------------------------------------------------- compare

export type VerdictKind = "better" | "worse" | "no_difference" | "disqualified";

export interface Verdict {
  run: string;
  vs: string;
  verdict: VerdictKind;
  delta: number;
  ci_lo: number;
  ci_hi: number;
  noise_floor: number | null;
  /** Present (true) when the floor was measured on an earlier pack's runs. */
  noise_floor_provisional?: boolean;
  mdd: number | null;
  sentence: string;
  /** v1.6: units both runs have a judgement on, of all units; null for a suite without a judge. */
  judged?: number | null;
  units?: number | null;
  /** DESIGN §8.4: the same verdict per language both runs scored (absent on old servers). */
  by_language?: Partial<Record<Lang, Omit<Verdict, "run" | "vs" | "by_language">>>;
}

export interface CompareCell {
  run: string;
  value: number | null;
  ci_lo: number | null;
  ci_hi: number | null;
  best: boolean;
  /** v1.3: true / false = a paired test was made (CI excludes / includes 0); null = no test was made. */
  sig_vs_ref: boolean | null;
}

export type IssueChange = "new" | "gone" | "worse" | "better" | "same";

export interface IssueDiff {
  issue_id: string;
  severity: Severity;
  per_run: { run: string; count: number; rate: number }[];
  change: IssueChange;
}

export interface PairedItem {
  unit_id: string;
  language: Lang;
  per_run: { run: string; score: number | null }[];
  spread: number;
}

export interface CompareSuite {
  verdicts: Verdict[];
  metrics: Record<string, Partial<Record<AggLang, CompareCell[]>>>;
  issues_diff: IssueDiff[];
  items: PairedItem[];
}

export interface Compare {
  reference: string;
  runs: RunSummary[];
  refused?: { reason: string } | null;
  suites: Partial<Record<SuiteId, CompareSuite>>;
}
