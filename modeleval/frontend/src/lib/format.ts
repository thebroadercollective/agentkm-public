// Formatting driven by the registry's `fmt` (API-CONTRACT: numbers are raw; the UI formats them).
//   score100  0-100 scale, one decimal          ("72.4")
//   pct       a fraction 0-1, shown as percent  ("94.1%"); deltas in percentage points
//   count     an integer                        ("3")
//   ratio     0-1, two decimals                 ("0.81")
//   utility   signed, two decimals              ("+0.62")
//   tokens    a token count, compact            ("12.4k")
import type { Fmt, Lang, RunStatus, Severity, Stage } from "../api/types";

const MINUS = "−";

function signed(s: string, v: number): string {
  if (v > 0) return `+${s}`;
  if (v < 0) return s.replace("-", MINUS);
  return s;
}

export function fmtValue(fmt: Fmt, v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  switch (fmt) {
    case "score100":
      return v.toFixed(1);
    case "pct":
      return `${(v * 100).toFixed(1)}%`;
    case "count":
      return String(Math.round(v));
    case "ratio":
      return v.toFixed(2);
    case "utility":
      return signed(v.toFixed(2), v);
    case "tokens":
      return fmtTokens(v);
  }
}

/** A difference between two values of the same metric (always signed). */
export function fmtDelta(fmt: Fmt, d: number | null | undefined): string {
  if (d === null || d === undefined || Number.isNaN(d)) return "–";
  switch (fmt) {
    case "score100":
      return signed(d.toFixed(1), d);
    case "pct":
      return `${signed((d * 100).toFixed(1), d)} pts`;
    case "count":
      return signed(String(Math.round(d)), d);
    case "ratio":
    case "utility":
      return signed(d.toFixed(2), d);
    case "tokens":
      return signed(fmtTokens(d), d);
  }
}

/**
 * An unsigned size of a difference (noise floor, MDD), printed as the verdict sentence prints it:
 * score100 one decimal, pct in percentage points ("2.1 pts"), never a raw float.
 */
export function fmtMagnitude(fmt: Fmt, d: number | null | undefined): string {
  if (d === null || d === undefined || Number.isNaN(d)) return "–";
  return fmtDelta(fmt, Math.abs(d)).replace(/^\+/, "");
}

export function fmtCI(fmt: Fmt, lo: number | null | undefined, hi: number | null | undefined): string {
  if (lo === null || lo === undefined || hi === null || hi === undefined) return "";
  return `[${fmtValue(fmt, lo)}, ${fmtValue(fmt, hi)}]`;
}

export function fmtTokens(v: number): string {
  const a = Math.abs(v);
  if (a >= 1e6) return `${(v / 1e6).toFixed(2)}M`;
  if (a >= 1e4) return `${(v / 1e3).toFixed(0)}k`;
  if (a >= 1e3) return `${(v / 1e3).toFixed(1)}k`;
  return String(Math.round(v));
}

export function fmtInt(v: number): string {
  return v.toLocaleString("en-US");
}

export function fmtRate(v: number | undefined): string {
  if (v === undefined || v === null) return "–";
  if (v === 0) return "0%";
  if (v < 0.001) return "<0.1%";
  return `${(v * 100).toFixed(1)}%`;
}

export function fmtElapsed(s: number): string {
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = Math.floor(s % 60);
  if (h) return `${h} h ${String(m).padStart(2, "0")} min`;
  if (m) return `${m} min ${String(sec).padStart(2, "0")} s`;
  return `${sec} s`;
}

export function fmtDate(epoch: number): string {
  const d = new Date(epoch * 1000);
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

export function fmtDateTime(epoch: number): string {
  const d = new Date(epoch * 1000);
  return `${fmtDate(epoch)}, ${d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}`;
}

export const LANG_LABEL: Record<Lang | "all", string> = {
  en: "EN",
  ru: "RU",
  zh: "ZH",
  all: "Overall",
};

export const LANG_NAME: Record<Lang, string> = { en: "English", ru: "Russian", zh: "Chinese" };

export const STATUS_LABEL: Record<RunStatus, string> = {
  queued: "Queued",
  running: "Running",
  paused: "Paused",
  scoring: "Scoring",
  complete: "Complete",
  failed: "Failed",
  cancelled: "Cancelled",
};

export const STAGE_LABEL: Record<Stage, string> = {
  preflight: "Preflight",
  generate: "Generate",
  score: "Score",
  judge: "Judge",
  summarise: "Summarise",
  done: "Done",
};

export const SEVERITY_LABEL: Record<Severity, string> = {
  critical: "Critical",
  major: "Major",
  minor: "Minor",
};

export const SEVERITY_RANK: Record<Severity, number> = { critical: 0, major: 1, minor: 2 };

export const GROUP_LABEL: Record<string, string> = {
  headline: "Headline",
  quality: "Quality",
  contract: "Output contract",
  fidelity: "Fidelity",
  mechanism: "Mechanism",
  reliability: "Secondary calls",
};

export const GROUP_ORDER = ["headline", "quality", "contract", "fidelity", "reliability", "mechanism"];
