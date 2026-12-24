// Comparison helpers shared by the Compare view and its tests.
import type { CompareCell, Direction, RunSummary, VerdictKind } from "../api/types";

export const RUN_LETTERS = ["A", "B", "C"] as const;
export type RunLetter = (typeof RUN_LETTERS)[number];

/** Run letters follow the order of `runs` in the compare response; the reference is always A. */
export function runLetters(runs: RunSummary[], reference: string): Record<string, RunLetter> {
  const ordered = [...runs].sort((a, b) =>
    a.id === reference ? -1 : b.id === reference ? 1 : 0,
  );
  return Object.fromEntries(ordered.map((r, i) => [r.id, RUN_LETTERS[i]]));
}

/**
 * The run ids holding the better value in one metric x language cell, respecting the registry's
 * direction ("higher" or "lower" is better). A tie for best marks nobody: nothing stands out.
 */
export function bestRuns(cells: CompareCell[], direction: Direction): string[] {
  const vals = cells.filter((c) => c.value !== null) as (CompareCell & { value: number })[];
  if (vals.length < 2) return [];
  const best = direction === "higher" ? Math.max(...vals.map((c) => c.value)) : Math.min(...vals.map((c) => c.value));
  const winners = vals.filter((c) => c.value === best);
  return winners.length === vals.length ? [] : winners.length === 1 ? [winners[0].run] : [];
}

export interface VerdictLook {
  tone: "ok" | "error" | "neutral" | "critical";
  icon: "arrow-up" | "arrow-down" | "equal" | "error";
  word: string;
}

export const VERDICT_LOOK: Record<VerdictKind, VerdictLook> = {
  better: { tone: "ok", icon: "arrow-up", word: "Better" },
  worse: { tone: "error", icon: "arrow-down", word: "Worse" },
  no_difference: { tone: "neutral", icon: "equal", word: "No difference detected" },
  disqualified: { tone: "critical", icon: "error", word: "Disqualified" },
};
