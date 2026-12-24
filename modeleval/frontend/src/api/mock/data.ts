// Mock fixtures for the kmeval UI. Every value here is synthetic: no corpus text, no real document
// ids, no real results. Numbers come from a seeded generator so screenshots are reproducible.
import type {
  AggLang,
  Cell,
  Compare,
  CompareCell,
  CompareSuite,
  Deviation,
  IssueDiff,
  IssueResult,
  ItemDetail,
  ItemRow,
  Lang,
  MetricDef,
  PackSummary,
  PairedItem,
  PreflightReport,
  Progress,
  Registry,
  Results,
  RunDetail,
  RunSummary,
  SuiteId,
  Stage,
  SuiteResult,
  Verdict,
} from "../types";
import { AGG_LANGS, LANGS } from "../types";
import registryJson from "./registry.json";

export const REGISTRY = registryJson as unknown as Registry;

export const KM_SHA = "4f1c9e27b8d3";
const OLD_KM_SHA = "9a07d2c1e6f4";
const DAY = 86400;
export const NOW = 1793750400; // fixed clock for fixtures (2026-11-04)

function rng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function hash(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return h >>> 0;
}

const round = (v: number, d = 4) => Math.round(v * 10 ** d) / 10 ** d;

// ------------------------------------------------------------------ deviations

export const DEVIATIONS: Record<SuiteId, Deviation[]> = {
  extract: [
    {
      id: "D1",
      title: "Temperature 0 for every candidate call",
      key: "extraction.temperature",
      production: "0.2",
      kmeval: "0",
      reason: "Replicate runs must be comparable; noise is measured separately.",
    },
    {
      id: "D3",
      title: "Frozen chunk sets",
      reason: "Chunks come from the pack, not a fresh parse, so every run sees the same input.",
    },
  ],
  generate: [
    {
      id: "D1",
      title: "Temperature 0 for every candidate call",
      key: "composer.temperature",
      production: "0.3",
      kmeval: "0",
      reason: "Replicate runs must be comparable; noise is measured separately.",
    },
    {
      id: "D4",
      title: "Gold evidence forced into the context",
      reason: "Retrieval is held fixed so the score measures composition only.",
    },
  ],
  adjudication: [
    {
      id: "D6",
      title: "Frozen batches of up to 8 pairs",
      reason: "Batch membership and order are part of the pack, so batching cannot move the score.",
    },
  ],
};

// ------------------------------------------------------------------ packs

const TOPICS = ["hydro", "seismo", "software", "synthetic"];
const GEN_FAMILIES = ["point", "synthesis", "unanswerable", "cross"];

function packCounts(suite: SuiteId): Record<string, number> {
  const r = rng(hash(suite));
  const out: Record<string, number> = {};
  for (const l of LANGS) {
    if (suite === "adjudication") {
      out[`${l}/-/-`] = 30;
      continue;
    }
    for (const t of TOPICS) {
      if (suite === "extract") out[`${l}/${t}/-`] = 8 + Math.floor(r() * 6);
      else for (const f of GEN_FAMILIES) out[`${l}/${t}/${f}`] = 2 + Math.floor(r() * 4);
    }
  }
  return out;
}

export const PACKS: PackSummary[] = (["extract", "generate", "adjudication"] as SuiteId[]).map(
  (suite, i) => ({
    pack_id: `${suite}-v3`,
    suite,
    version: 3,
    km_sha: KM_SHA,
    counts: packCounts(suite),
    deviations: DEVIATIONS[suite],
    budget_output_tokens: [260000, 240000, 170000][i],
    calibration:
      suite === "extract"
        ? { noise_floor: 1.6, mdd: 4.8, judge_canary_baseline: 0.95, replicates: 2 }
        : suite === "generate"
          ? { noise_floor: 2.0, mdd: 5.5, judge_canary_baseline: 0.93, replicates: 2 }
          : { noise_floor: 0.03, mdd: 0.09, replicates: 2 },
    judge:
      suite === "adjudication"
        ? null
        : {
            model: "claude-opus-5-6",
            prompt_sha256: "3e9f0b1c7a2d5e48f6c1a9b07d3e2f5a8c4b6d1e9f0a3c5b7d2e4f6a8b0c1d3e",
            rubric_sha256: "a1c3e5f7092b4d6f8a0c2e4f6b8d0a2c4e6f8b0d2a4c6e8f0b2d4a6c8e0f2b4d",
            locality: "external API — owner exception R-139-2",
          },
    installed_at: NOW - 6 * DAY,
    default: true,
  }),
);

export function packManifest(id: string) {
  const p = PACKS.find((x) => x.pack_id === id);
  if (!p) return null;
  return {
    ...p,
    schema_version: 1,
    items_sha256: "5b2e8d0f3a6c9e1b4d7f0a2c5e8b1d4f7a0c3e6b9d2f5a8c1e4b7d0a3c6e9f2b",
    prompt_shas: { extractor: "c0ffee12a9b8", support_judge: "beadfeed3c4d" },
    notes: "Synthetic manifest for the UI mock.",
  };
}

// ------------------------------------------------------------------ runs

interface MockRun extends RunDetail {
  quality: Partial<Record<SuiteId, number>>;
  canaryFail?: SuiteId[];
  disq?: Partial<Record<SuiteId, string[]>>;
  langCollapse?: Lang;
}

const PREFLIGHT_OK: PreflightReport = {
  root: "qwen3.8-35b-a3b",
  max_model_len: 131072,
  checks: [
    { id: "models", label: "Model is listed at /v1/models", status: "ok", detail: "Root qwen3.8-35b-a3b.", blocks: [] },
    { id: "window", label: "Context window at least 65,535 tokens", status: "ok", detail: "131,072 tokens.", blocks: [] },
    { id: "json_schema", label: "Strict JSON schema is honoured", status: "ok", detail: "Enum probe answered inside the enum.", blocks: [] },
    { id: "repetition", label: "Repetition detection accepted", status: "ok", detail: "The key is accepted and enforced.", blocks: [] },
    { id: "think_absent", label: "No thinking when the thinking key is absent", status: "ok", detail: "0 reasoning tokens.", blocks: [] },
    { id: "think_false", label: "No thinking when thinking is off", status: "ok", detail: "0 reasoning tokens.", blocks: [] },
    { id: "think_true", label: "Thinks when thinking is on", status: "ok", detail: "412 reasoning tokens.", blocks: [] },
    { id: "budget", label: "Thinking budget is honoured", status: "ok", detail: "Stopped at 512 of 512.", blocks: [] },
    { id: "finish", label: "Native finish reason is reported", status: "ok", detail: "stop / length are distinguished.", blocks: [] },
  ],
  proposed_deviations: [],
};

export function preflightFor(model: string, url: string): PreflightReport {
  const r = structuredClone(PREFLIGHT_OK);
  r.root = model || r.root;
  if (/nvfp4|small|32k/i.test(model + url)) {
    r.max_model_len = 32768;
    const w = r.checks.find((c) => c.id === "window")!;
    w.status = "warn";
    w.detail = "32,768 tokens. kmeval will cap long contexts and record deviation D9.";
    r.proposed_deviations.push({
      id: "D9",
      title: "Context window below production",
      key: "extraction.max_context",
      production: "65535",
      kmeval: "32768",
      reason: "The candidate serve is configured with a shorter window.",
    });
    const rep = r.checks.find((c) => c.id === "repetition")!;
    rep.status = "warn";
    rep.detail = "The key is accepted but ignored; kmeval falls back to its own n-gram detector.";
  }
  if (/think/i.test(model)) {
    const t = r.checks.find((c) => c.id === "think_absent")!;
    t.status = "fail";
    t.detail = "1,904 reasoning tokens with the key absent. km-extract expects none.";
    t.blocks = ["extract"];
  }
  return r;
}

function baseRun(p: Partial<MockRun> & Pick<MockRun, "id" | "created_at" | "status" | "model_name" | "quantization" | "suites">): MockRun {
  return {
    candidate_model: p.model_name.toLowerCase().replace(/\s+/g, "-"),
    pack_ids: Object.fromEntries(p.suites.map((s) => [s, `${s}-v3`])),
    km_sha: KM_SHA,
    saved: false,
    name: null,
    description: null,
    headline: null,
    preflight: PREFLIGHT_OK,
    deviations: p.suites.flatMap((s) => DEVIATIONS[s]),
    scorings: [],
    quality: {},
    ...p,
  };
}

const ALL: SuiteId[] = ["extract", "generate", "adjudication"];

export function initialRuns(): MockRun[] {
  const runs: MockRun[] = [
    baseRun({
      id: "r-7k2m",
      created_at: NOW - 3 * 3600,
      status: "running",
      model_name: "Qwen3.8 35B-A3B",
      quantization: "AWQ int4",
      suites: ["generate", "adjudication"],
    }),
    baseRun({
      id: "r-6p0d",
      created_at: NOW - 5 * 3600,
      status: "paused",
      model_name: "Mistral Large 3",
      quantization: "FP8",
      suites: ["extract"],
    }),
    baseRun({
      id: "r-base1",
      created_at: NOW - 9 * DAY,
      status: "complete",
      model_name: "Qwen3.8 35B-A3B",
      quantization: "FP8",
      suites: ALL,
      saved: true,
      name: "Incumbent baseline, replicate 1",
      description:
        "Production serve as of October. First of two temperature-0 replicates used to set the noise floor for every pack.",
      quality: { extract: 0, generate: 0, adjudication: 0 },
    }),
    baseRun({
      id: "r-base2",
      created_at: NOW - 8 * DAY,
      status: "complete",
      model_name: "Qwen3.8 35B-A3B",
      quantization: "FP8",
      suites: ALL,
      saved: true,
      name: "Incumbent baseline, replicate 2",
      description: "Second replicate of the production serve, same packs and judge.",
      quality: { extract: 0.02, generate: -0.03, adjudication: 0.01 },
    }),
    baseRun({
      id: "r-nv4q",
      created_at: NOW - 2 * DAY,
      status: "complete",
      model_name: "Qwen3.8 35B-A3B",
      quantization: "NVFP4",
      suites: ALL,
      saved: true,
      name: "NVFP4 candidate",
      description:
        "Same weights quantised to NVFP4 on the second host. Faster, but check the adjudication false merges before considering it.",
      quality: { extract: -0.15, generate: 0.55, adjudication: -0.4 },
      disq: { adjudication: ["A-FM"] },
      langCollapse: "zh",
    }),
    baseRun({
      id: "r-g27b",
      created_at: NOW - 1 * DAY,
      status: "complete",
      model_name: "Gemma 4 27B",
      quantization: "BF16",
      suites: ALL,
      quality: { extract: -0.6, generate: -0.05, adjudication: 0.2 },
    }),
    baseRun({
      id: "r-old1",
      created_at: NOW - 40 * DAY,
      status: "complete",
      model_name: "Qwen3.8 35B-A3B",
      quantization: "FP8",
      suites: ["generate"],
      km_sha: OLD_KM_SHA,
      pack_ids: { generate: "generate-v2" },
      quality: { generate: -0.2 },
      canaryFail: ["generate"],
    }),
    baseRun({
      id: "r-f41l",
      created_at: NOW - 3 * DAY,
      status: "failed",
      model_name: "Llama 4.2 70B",
      quantization: "GPTQ int4",
      suites: ["generate"],
    }),
    baseRun({
      id: "r-c4nc",
      created_at: NOW - 4 * DAY,
      status: "cancelled",
      model_name: "Phi 5",
      quantization: "FP16",
      suites: ["extract", "generate"],
    }),
  ];
  for (const r of runs) {
    if (r.status === "complete") {
      r.scorings = [
        { id: `s-${r.id}-1`, judge_id: "claude-opus-5-6", scorer_version: "kmeval-scorer 1.0", created_at: r.created_at + 7200, current: true },
      ];
      r.headline = Object.fromEntries(
        r.suites.map((s) => {
          const res = suiteResult(r, s);
          return [
            s,
            {
              value: res.headline.value,
              ci_lo: res.headline.ci_lo,
              ci_hi: res.headline.ci_hi,
              disqualified: res.disqualifiers.length > 0,
            },
          ];
        }),
      );
    }
  }
  return runs;
}

export function summary(r: MockRun): RunSummary {
  const { id, created_at, status, model_name, quantization, candidate_model, suites, pack_ids, km_sha, saved, name, description, headline } = r;
  return { id, created_at, status, model_name, quantization, candidate_model, suites, pack_ids, km_sha, saved, name, description, headline };
}

export function detail(r: MockRun): RunDetail {
  const { quality: _q, canaryFail: _c, disq: _d, langCollapse: _l, ...rest } = r;
  return rest;
}

export type { MockRun };

// ------------------------------------------------------------------ results

const LANG_SHIFT: Record<Lang, number> = { en: 0.02, ru: 0, zh: -0.04 };

function metricValue(m: MetricDef, q: number, lang: AggLang, r: () => number, collapse: boolean): number {
  const shift = (lang === "all" ? 0 : LANG_SHIFT[lang]) + (collapse ? -0.35 : 0);
  const good = m.direction === "higher";
  const j = (r() - 0.5) * 0.04;
  switch (m.fmt) {
    case "score100":
      return round(Math.max(5, Math.min(98, 68 + q * 9 + shift * 100 + j * 100)), 2);
    case "pct":
      return good
        ? round(Math.max(0.05, Math.min(0.995, 0.86 + q * 0.06 + shift + j)))
        : round(Math.max(0.001, 0.05 - q * 0.03 - shift * 0.5 + j * 0.3));
    case "count":
      return Math.max(0, Math.round(2 - q * 2 + r() * 2 - (lang === "all" ? 0 : 1)));
    case "ratio":
      return round(Math.max(0.2, Math.min(0.99, 0.74 + q * 0.06 + shift + j)));
    case "utility":
      return round(Math.max(-1, Math.min(1, 0.62 + q * 0.12 + shift + j)), 3);
    case "tokens":
      return Math.round(640 - q * 90 + r() * 80);
  }
}

function halfWidth(m: MetricDef, lang: AggLang, value: number): number {
  const k = lang === "all" ? 1 : 1.7;
  switch (m.fmt) {
    case "score100":
      return round(2.4 * k, 2);
    case "pct":
      return round(Math.min(0.06, Math.max(0.01, Math.sqrt(value * (1 - value) / 90) * 1.96)) * k);
    case "count":
      return 0;
    case "ratio":
      return round(0.03 * k);
    case "utility":
      return round(0.05 * k, 3);
    case "tokens":
      return Math.round(30 * k);
  }
}

const N_UNITS: Record<SuiteId, number> = { extract: 96, generate: 80, adjudication: 90 };

export function suiteResult(run: MockRun, suite: SuiteId): SuiteResult {
  const def = REGISTRY.suites[suite];
  const q = run.quality[suite] ?? 0;
  const r = rng(hash(run.id + suite));
  const metrics: SuiteResult["metrics"] = {};
  for (const m of def.metrics) {
    const row: Partial<Record<AggLang, Cell>> = {};
    for (const lang of AGG_LANGS) {
      const collapse = run.langCollapse === lang && m.group === "headline" && suite === "extract";
      let value = metricValue(m, q, lang, r, collapse);
      if (m.id === "false_merges_signal") value = run.disq?.[suite]?.includes("A-FM") ? (lang === "all" ? 2 : lang === "zh" ? 2 : 0) : 0;
      if (m.id === "false_merges" && run.disq?.[suite]?.includes("A-FM")) value = lang === "all" ? 3 : lang === "zh" ? 2 : lang === "ru" ? 1 : 0;
      const n = lang === "all" ? N_UNITS[suite] : N_UNITS[suite] / 3;
      const hw = halfWidth(m, lang, value);
      row[lang] = m.fmt === "count" ? { value, ci_lo: null, ci_hi: null, n } : { value, ci_lo: round(value - hw), ci_hi: round(value + hw), n };
    }
    // overall = mean of languages for continuous metrics (keeps the grid coherent)
    if (m.fmt !== "count") {
      const mean = LANGS.reduce((a, l) => a + (row[l]!.value ?? 0), 0) / 3;
      const hw = halfWidth(m, "all", mean);
      row.all = { value: round(mean), ci_lo: round(mean - hw), ci_hi: round(mean + hw), n: N_UNITS[suite] };
    }
    metrics[m.id] = row;
  }
  const head = metrics[def.headline]!.all!;
  const pack = PACKS.find((p) => p.suite === suite)!;
  const issues: IssueResult[] = [];
  const rr = rng(hash(run.id + suite + "issues"));
  for (const iss of def.issues) {
    const fires = rr() < 0.35 - q * 0.2 || run.disq?.[suite]?.includes(iss.id) || (iss.id === "X-LANGGAP" && run.langCollapse && suite === "extract");
    if (!fires) continue;
    const count = run.disq?.[suite]?.includes(iss.id) ? 2 : 1 + Math.floor(rr() * 9);
    const n = N_UNITS[suite];
    const rates: Partial<Record<AggLang, number>> = { all: round(count / n) };
    for (const l of LANGS) rates[l] = round((count * (l === (run.langCollapse ?? "zh") ? 0.6 : 0.2)) / (n / 3));
    issues.push({
      issue_id: iss.id,
      severity: iss.severity,
      count,
      rates,
      examples: Array.from({ length: Math.min(count, 4) }, (_, i) => `${suite.slice(0, 3)}-${String(3 + i * 7).padStart(3, "0")}`),
    });
  }
  const sev = { critical: 0, major: 1, minor: 2 };
  issues.sort((a, b) => sev[a.severity] - sev[b.severity] || b.count - a.count);
  return {
    headline: {
      value: head.value!,
      ci_lo: head.ci_lo!,
      ci_hi: head.ci_hi!,
      mdd: (pack.calibration.mdd as number) ?? null,
      noise_floor: (pack.calibration.noise_floor as number) ?? null,
    },
    disqualifiers: run.disq?.[suite] ?? [],
    metrics,
    issues,
    trust: suite === "adjudication" ? { en: "human-gold", ru: "mixed", zh: "silver" } : { en: "silver", ru: "silver", zh: "silver" },
    // Run rows that name this suite (RUN-ANYWAY) join the pack's deviations, as on the server.
    deviations: [...DEVIATIONS[suite], ...run.deviations.filter((d) => d.suite === suite)],
    units: suite === "adjudication" ? null : { all: { judged: N_UNITS[suite], total: N_UNITS[suite] } },
  };
}

export function results(run: MockRun): Results {
  const canary: Results["scoring"]["judge_canary"] = {};
  for (const s of run.suites) {
    if (s === "adjudication") continue;
    const fail = run.canaryFail?.includes(s);
    canary[s] = fail
      ? { acc: 0.71, lo: 0.58, hi: 0.82, n: 48, reliable: false, unanswered: 6, asked: 54, short_kinds: [] }
      : { acc: 0.96, lo: 0.88, hi: 0.99, n: 48, reliable: true, unanswered: 0, asked: 48, short_kinds: [] };
  }
  return {
    scoring: {
      id: run.scorings[0]?.id ?? `s-${run.id}-1`,
      judge_id: "claude-opus-5-6",
      judge_locality: "external API — owner exception R-139-2",
      scorer_version: "kmeval-scorer 1.0",
      judge_canary: canary,
    },
    suites: Object.fromEntries(run.suites.map((s) => [s, suiteResult(run, s)])),
  };
}

// ------------------------------------------------------------------ items

export function items(run: MockRun, suite: SuiteId): ItemRow[] {
  const r = rng(hash(run.id + suite + "items"));
  const res = suiteResult(run, suite);
  const issueIds = res.issues.map((i) => i.issue_id);
  const out: ItemRow[] = [];
  const n = 60;
  for (let i = 0; i < n; i++) {
    const language = LANGS[i % 3];
    const topic = suite === "adjudication" ? null : TOPICS[Math.floor(i / 3) % 4];
    const family = suite === "generate" ? GEN_FAMILIES[Math.floor(i / 12) % 4] : null;
    const base = suite === "adjudication" ? res.headline.value : res.headline.value / 100;
    const score = round(Math.max(suite === "adjudication" ? -10 : 0, Math.min(1, base + (r() - 0.5) * 0.6)), 3);
    const unit = `${suite.slice(0, 3)}-${String(i).padStart(3, "0")}`;
    const its = issueIds.filter((id) => res.issues.find((x) => x.issue_id === id)!.examples.includes(unit) || r() < 0.06);
    out.push({ unit_id: unit, item_id: `${suite}-item-${Math.floor(i / 2)}`, language, topic, family, score, issues: its });
  }
  return out;
}

export function itemDetail(run: MockRun, suite: SuiteId, unit: string): ItemDetail | null {
  const row = items(run, suite).find((x) => x.unit_id === unit);
  if (!row) return null;
  const synthetic = "Synthetic fixture text (the mock layer holds no corpus content).";
  if (suite === "generate") {
    return {
      input: { question: `Fixture question ${unit}: what interval does the synthetic procedure specify?`, target_language: row.language, blocks: 6, family: row.family },
      calls: [
        {
          step: "compose",
          seq: 1,
          request: { model: "km-generate", messages: [{ role: "system", content: "[composer prompt, 2,114 tokens]" }, { role: "user", content: synthetic }], max_tokens: 1800 },
          response: { choices: [{ message: { content: "The procedure specifies a 30-day interval [1]." }, finish_reason: "stop" }] },
          usage: { prompt_tokens: 3920, completion_tokens: 212, reasoning_tokens: 0 },
          finish_reason: "stop",
        },
        {
          step: "keywords",
          seq: 2,
          request: { model: "km-generate", messages: [{ role: "user", content: "[keyword prompt]" }] },
          response: { choices: [{ message: { content: '{"terms": ["interval", "procedure"]}' } }] },
          usage: { prompt_tokens: 310, completion_tokens: 14, reasoning_tokens: 0 },
          finish_reason: "stop",
        },
      ],
      delivered: { answer: "The procedure specifies a 30-day interval [1].", citations: ["[1] fixture-doc-a, p. 4"], flagged: false },
      judge: { completeness: "2 of 3 checklist facts", faithfulness: "all statements supported", abstained: false, labels: ["F1: covered", "F2: covered", "F3: missing"] },
      metrics: { completeness: 0.67, faithfulness: 1, language_ok: true },
      score: row.score,
    };
  }
  if (suite === "extract") {
    return {
      input: { chunks: 4, scored_chunks: 2, language: row.language, topic: row.topic, chunk_preview: synthetic },
      calls: [
        {
          step: "extract.pass1",
          seq: 1,
          request: { model: "km-extract", response_format: { type: "json_schema" }, messages: [{ role: "user", content: "[extractor v1.3 prompt + 4 chunks]" }] },
          response: { choices: [{ message: { content: '{"claims": [{"entity": "Fixture pump", "attribute": "interval", "value_raw": "30 days"}]}' }, finish_reason: "stop" }] },
          usage: { prompt_tokens: 5120, completion_tokens: 688, reasoning_tokens: 0 },
          finish_reason: "stop",
        },
        {
          step: "extract.pass2",
          seq: 2,
          request: { model: "km-extract", messages: [{ role: "user", content: "[saturation pass]" }] },
          response: { choices: [{ message: { content: '{"claims": []}' }, finish_reason: "stop" }] },
          usage: { prompt_tokens: 5400, completion_tokens: 40, reasoning_tokens: 0 },
          finish_reason: "stop",
        },
      ],
      delivered: { stored_claims: 3, dropped_by_validator: 1 },
      judge: { keyfacts: ["K1: captured", "K2: partial", "K3: missed"], claims: ["C1: S", "C2: S", "C3: P (scope)"] },
      metrics: { keyfact_recall: 0.5, claim_precision: 0.83 },
      score: row.score,
    };
  }
  return {
    input: { pairs: 8, language: row.language, canary: false },
    calls: [
      {
        step: "adjudicate",
        seq: 1,
        request: { model: "km-adjudication", messages: [{ role: "user", content: "[8 fixture entity pairs]" }] },
        response: { choices: [{ message: { content: '[{"pair": 1, "decision": "merge", "confidence": 0.9}]' }, finish_reason: "stop" }] },
        usage: { prompt_tokens: 2900, completion_tokens: 380, reasoning_tokens: 0 },
        finish_reason: "stop",
      },
    ],
    delivered: { decisions: ["merge", "reject", "abstain", "merge", "reject", "reject", "merge", "abstain"] },
    judge: { gold: ["accept", "reject", "reject", "accept", "reject", "reject", "accept", "unsure"] },
    metrics: { correct: 6, abstain: 2, false_merge: 0 },
    score: row.score,
  };
}

// ------------------------------------------------------------------ progress

export interface LiveState {
  startedAt: number; // ms
  pausedAt: number | null;
  pausedMs: number;
  cancelled: boolean;
}

const RATE = 0.4; // items per second in the mock

export function progressFor(run: MockRun, live: LiveState | undefined, nowMs: number): Progress {
  if (!live) {
    const finished = run.status === "complete";
    return {
      status: run.status,
      suites: Object.fromEntries(
        run.suites.map((s) => {
          const total = N_UNITS[s];
          const plan = PACKS.find((p) => p.suite === s)!.budget_output_tokens;
          return [
            s,
            {
              stage: finished ? "done" : run.status === "failed" ? "generate" : "generate",
              done: finished ? total : Math.floor(total * 0.4),
              total,
              out_tokens: finished ? Math.round(plan * 0.92) : Math.round(plan * 0.38),
              plan_tokens: plan,
              issues: {},
              last_error: run.status === "failed" ? "HTTP 503 from the candidate endpoint after 5 retries; run stopped." : null,
            },
          ];
        }),
      ),
      elapsed_s: finished ? 5400 : 1300,
      log_tail: run.status === "failed" ? ["12:04:11 generate gen-031: HTTP 503, retry 5 of 5", "12:04:11 run stopped: endpoint unavailable"] : [],
    };
  }
  const end = live.pausedAt ?? nowMs;
  const elapsedMs = end - live.startedAt - live.pausedMs;
  const t = Math.max(0, elapsedMs / 1000);
  const suites: Progress["suites"] = {};
  const log: string[] = [];
  let allDone = true;
  run.suites.forEach((s, idx) => {
    const total = N_UNITS[s];
    const plan = PACKS.find((p) => p.suite === s)!.budget_output_tokens;
    const offset = 30 + idx * 160; // seconds already done before the mock loaded
    const tt = t + offset;
    const preflightEnd = 4;
    const genEnd = preflightEnd + total / RATE;
    const scoreEnd = genEnd + 6;
    const judgeEnd = scoreEnd + (s === "adjudication" ? 0 : 12);
    const sumEnd = judgeEnd + 4;
    let stage: Stage;
    let done: number;
    if (tt < preflightEnd) {
      stage = "preflight";
      done = 0;
    } else if (tt < genEnd) {
      stage = "generate";
      done = Math.floor((tt - preflightEnd) * RATE);
    } else if (tt < scoreEnd) {
      stage = "score";
      done = total;
    } else if (tt < judgeEnd) {
      stage = "judge";
      done = total;
    } else if (tt < sumEnd) {
      stage = "summarise";
      done = total;
    } else {
      stage = "done";
      done = total;
    }
    if (stage !== "done") allDone = false;
    const frac = done / total;
    const issues: Record<string, number> = {};
    const defs = REGISTRY.suites[s].issues;
    if (done > total * 0.15) issues[defs[0].id] = 1 + Math.floor((done - total * 0.15) / 30);
    if (done > total * 0.45) issues[defs[1].id] = 1;
    if (s === "generate" && done > total * 0.6) issues["G-LANG"] = 2;
    suites[s] = {
      stage,
      done,
      total,
      out_tokens: Math.round(plan * 1.04 * frac),
      plan_tokens: plan,
      issues,
      last_error: done > total * 0.3 ? `${s.slice(0, 3)}-0${Math.min(99, Math.floor(total * 0.3))}: response cut off at the token limit; retried once and recovered.` : null,
    };
    if (done > total * 0.3) log.push(`${s} ${s.slice(0, 3)}-0${Math.floor(total * 0.3)}: finish_reason=length, retry 1 of 2`);
    if (done > total * 0.3) log.push(`${s} ${s.slice(0, 3)}-0${Math.floor(total * 0.3)}: recovered on retry`);
    if (done > total * 0.5) log.push(`${s}: ${done} of ${total} done`);
  });
  const status = live.cancelled ? "cancelled" : live.pausedAt ? "paused" : allDone ? "complete" : Object.values(suites).some((x) => x && x.stage !== "generate" && x.stage !== "preflight" && x.stage !== "done") ? "scoring" : "running";
  return { status, suites, elapsed_s: Math.round(t + 1900), log_tail: log.slice(-8) };
}

// ------------------------------------------------------------------ compare

function sentenceFor(suiteTitle: string, endpoint: string, label: string, v: Omit<Verdict, "sentence">, fmtDelta: (d: number) => string, runLabel: string, refLabel: string): string {
  const ci = `${fmtDelta(v.delta)} [${fmtDelta(v.ci_lo)}, ${fmtDelta(v.ci_hi)}] ${label}`;
  const tail = `noise floor ${v.noise_floor}; MDD ${v.mdd}.`;
  void suiteTitle;
  if (v.verdict === "disqualified") return `Model ${runLabel} is disqualified for ${endpoint}: A-FM ×2 (false merges on containment pairs).`;
  if (v.verdict === "no_difference" && v.mdd == null) return `No difference detected between ${runLabel} and ${refLabel} for ${endpoint}: ${ci}; noise floor not calibrated; MDD not calibrated.`;
  if (v.verdict === "better") return `Model ${runLabel} is better than ${refLabel} for ${endpoint}: ${ci}; ${tail}`;
  if (v.verdict === "worse") return `Model ${runLabel} is worse than ${refLabel} for ${endpoint}: ${ci}; ${tail}`;
  return `No difference detected between ${runLabel} and ${refLabel} for ${endpoint}: ${ci}; this pack can detect differences of ${v.mdd} or more.`;
}

const LANG_WORD: Record<Lang, string> = { en: "English", ru: "Russian", zh: "Chinese" };

export function compare(all: MockRun[], ids: string[], reference: string): Compare {
  const runs = ids.map((id) => all.find((r) => r.id === id)).filter((r): r is MockRun => !!r);
  const ref = runs.find((r) => r.id === reference) ?? runs[0];
  const out: Compare = { reference: ref.id, runs: runs.map(summary), suites: {} };
  const shas = new Set(runs.map((r) => r.km_sha));
  if (shas.size > 1) {
    const odd = runs.find((r) => r.km_sha !== ref.km_sha)!;
    out.refused = {
      reason: `Run ${odd.id} was evaluated on a different pack (${Object.values(odd.pack_ids).join(", ")}) built for AgentKM ${odd.km_sha}, while the reference used ${Object.values(ref.pack_ids).join(", ")} for ${ref.km_sha}. Scores from different packs cannot be compared.`,
    };
    return out;
  }
  const notDone = runs.find((r) => r.status !== "complete");
  if (notDone) {
    out.refused = { reason: `Run ${notDone.id} has no finished scoring yet (status: ${notDone.status}).` };
    return out;
  }
  const letters = ["A", "B", "C"];
  const label = (id: string) => letters[runs.findIndex((r) => r.id === id)] ?? "?";
  const suites = ALL.filter((s) => runs.every((r) => r.suites.includes(s)));
  for (const s of suites) {
    const def = REGISTRY.suites[s];
    const res = runs.map((r) => suiteResult(r, s));
    const refRes = res[runs.indexOf(ref)];
    const head = def.metrics.find((m) => m.id === def.headline)!;
    const pack = PACKS.find((p) => p.suite === s)!;
    const nf = pack.calibration.noise_floor as number;
    const mdd = pack.calibration.mdd as number;
    const fmtD = (d: number) => {
      const v = head.fmt === "score100" ? d.toFixed(1) : d.toFixed(2);
      return d >= 0 ? `+${v}` : v.replace("-", "−");
    };
    const verdicts: Verdict[] = [];
    runs.forEach((r, i) => {
      if (r.id === ref.id) return;
      const delta = round(res[i].headline.value - refRes.headline.value, 3);
      const hw = head.fmt === "score100" ? 3.6 : 0.06;
      const lo = round(delta - hw, 3);
      const hi = round(delta + hw, 3);
      let verdict: Verdict["verdict"] = "no_difference";
      if (res[i].disqualifiers.length) verdict = "disqualified";
      else if (lo > 0 && delta > nf) verdict = "better";
      else if (hi < 0 && -delta > nf) verdict = "worse";
      const v = { run: r.id, vs: ref.id, verdict, delta, ci_lo: lo, ci_hi: hi, noise_floor: nf, mdd };
      // DESIGN §8.4 per-language verdicts (v1.2 by_language), wider intervals than overall.
      const by_language: NonNullable<Verdict["by_language"]> = {};
      for (const l of LANGS) {
        const a = res[i].metrics[head.id]?.[l]?.value;
        const b = refRes.metrics[head.id]?.[l]?.value;
        if (a == null || b == null) continue;
        const ld = round(a - b, 3);
        const lhw = hw * 1.7;
        const llo = round(ld - lhw, 3);
        const lhi = round(ld + lhw, 3);
        let lv: Verdict["verdict"] = "no_difference";
        if (res[i].disqualifiers.length) lv = "disqualified";
        else if (llo > 0 && ld > nf) lv = "better";
        else if (lhi < 0 && -ld > nf) lv = "worse";
        const lrec = { run: r.id, vs: ref.id, verdict: lv, delta: ld, ci_lo: llo, ci_hi: lhi, noise_floor: nf, mdd };
        const { run: _r, vs: _v, ...rest } = lrec;
        void _r;
        void _v;
        by_language[l] = { ...rest, sentence: sentenceFor(def.title, `${def.endpoint} in ${LANG_WORD[l]}`, head.label, lrec, fmtD, label(r.id), label(ref.id)) };
      }
      verdicts.push({ ...v, sentence: sentenceFor(def.title, def.endpoint, head.label, v, fmtD, label(r.id), label(ref.id)), by_language });
    });
    const metrics: CompareSuite["metrics"] = {};
    for (const m of def.metrics) {
      const row: Partial<Record<AggLang, CompareCell[]>> = {};
      for (const lang of AGG_LANGS) {
        const cells = runs.map((r, i) => {
          const c = res[i].metrics[m.id]?.[lang];
          return { run: r.id, value: c?.value ?? null, ci_lo: c?.ci_lo ?? null, ci_hi: c?.ci_hi ?? null, best: false, sig_vs_ref: false };
        });
        const refCell = cells[runs.indexOf(ref)];
        for (const c of cells) {
          if (c.run === ref.id || c.value === null || refCell.value === null) continue;
          const hw = c.ci_hi !== null && c.ci_lo !== null ? (c.ci_hi - c.ci_lo) / 2 : 0;
          const rhw = refCell.ci_hi !== null && refCell.ci_lo !== null ? (refCell.ci_hi - refCell.ci_lo) / 2 : 0;
          c.sig_vs_ref = m.fmt === "count" ? c.value !== refCell.value : Math.abs(c.value - refCell.value) > Math.sqrt(hw * hw + rhw * rhw);
        }
        const vals = cells.map((c) => c.value).filter((v): v is number => v !== null);
        const best = m.direction === "higher" ? Math.max(...vals) : Math.min(...vals);
        const unique = vals.filter((v) => v === best).length === 1;
        if (unique) for (const c of cells) c.best = c.value === best;
        row[lang] = cells;
      }
      metrics[m.id] = row;
    }
    const ids = new Set(res.flatMap((x) => x.issues.map((i) => i.issue_id)));
    const issues_diff: IssueDiff[] = [...ids].map((id) => {
      const per_run = runs.map((r, i) => {
        const it = res[i].issues.find((x) => x.issue_id === id);
        return { run: r.id, count: it?.count ?? 0, rate: it?.rates.all ?? 0 };
      });
      const refc = per_run[runs.indexOf(ref)].count;
      const others = per_run.filter((p) => p.run !== ref.id).map((p) => p.count);
      const maxo = Math.max(...others);
      const change: IssueDiff["change"] =
        refc === 0 && maxo > 0 ? "new" : refc > 0 && maxo === 0 ? "gone" : maxo > refc ? "worse" : maxo < refc ? "better" : "same";
      return { issue_id: id, severity: def.issues.find((i) => i.id === id)!.severity, per_run, change };
    });
    const sev = { critical: 0, major: 1, minor: 2 };
    issues_diff.sort((a, b) => sev[a.severity] - sev[b.severity]);
    const its = runs.map((r) => items(r, s));
    const paired: PairedItem[] = its[0].map((row, k) => {
      const per_run = its.map((list, i) => ({ run: runs[i].id, score: list[k].score }));
      const sc = per_run.map((p) => p.score ?? 0);
      return { unit_id: row.unit_id, language: row.language, per_run, spread: round(Math.max(...sc) - Math.min(...sc), 3) };
    });
    paired.sort((a, b) => b.spread - a.spread);
    out.suites[s] = { verdicts, metrics, issues_diff, items: paired.slice(0, 50) };
  }
  return out;
}
