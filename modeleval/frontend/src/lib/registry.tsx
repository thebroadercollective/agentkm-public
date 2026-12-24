import { createContext, useContext } from "react";
import type { ReactNode } from "react";

import type { IssueDef, MetricDef, Registry, SuiteDef, SuiteId } from "../api/types";
import { GROUP_ORDER } from "./format";

const Ctx = createContext<Registry | null>(null);

export function RegistryProvider({ value, children }: { value: Registry; children: ReactNode }) {
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useRegistry(): Registry {
  const r = useContext(Ctx);
  if (!r) throw new Error("useRegistry outside RegistryProvider");
  return r;
}

export function suiteDef(reg: Registry, suite: SuiteId): SuiteDef {
  return reg.suites[suite];
}

export function metricDef(reg: Registry, suite: SuiteId, id: string): MetricDef | undefined {
  return reg.suites[suite]?.metrics.find((m) => m.id === id);
}

export function issueDef(reg: Registry, suite: SuiteId, id: string): IssueDef | undefined {
  return reg.suites[suite]?.issues.find((m) => m.id === id);
}

/** The suite's metrics grouped by registry group, in a stable reading order. */
export function groupedMetrics(def: SuiteDef): { group: string; metrics: MetricDef[] }[] {
  const groups = new Map<string, MetricDef[]>();
  for (const m of def.metrics) {
    const g = groups.get(m.group) ?? [];
    g.push(m);
    groups.set(m.group, g);
  }
  const known = GROUP_ORDER.filter((g) => groups.has(g));
  const extra = [...groups.keys()].filter((g) => !GROUP_ORDER.includes(g));
  return [...known, ...extra].map((group) => ({ group, metrics: groups.get(group)! }));
}
