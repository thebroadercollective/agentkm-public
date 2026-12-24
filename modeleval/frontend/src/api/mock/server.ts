// In-browser mock of API-CONTRACT.md v1 (enabled by `?mock=1` or VITE_MOCK=1). Stateful for the
// session: saves, deletes, pause/resume/cancel and new runs all behave like the real service.
import type { Transport, TransportResponse } from "../client";
import { countWords } from "../../lib/words";
import type { CreateRunRequest, PreflightRequest, SuiteId } from "../types";
import {
  compare,
  detail,
  initialRuns,
  itemDetail,
  items,
  NOW,
  packManifest,
  PACKS,
  preflightFor,
  progressFor,
  REGISTRY,
  results,
  summary,
} from "./data";
import type { LiveState, MockRun } from "./data";

/** Items per page (the contract leaves the page size to the server; see the lane report). */
export const PAGE_SIZE = 25;

export function createMockServer(clock: () => number = () => Date.now()) {
  const runs: MockRun[] = initialRuns();
  const live = new Map<string, LiveState>();
  const t0 = clock();
  live.set("r-7k2m", { startedAt: t0, pausedAt: null, pausedMs: 0, cancelled: false });
  live.set("r-6p0d", { startedAt: t0 + 45000, pausedAt: t0 + 45000, pausedMs: 0, cancelled: false });
  let seq = 0;

  const ok = (body: unknown): TransportResponse => ({ status: 200, body });
  const err = (status: number, detail: string): TransportResponse => ({ status, body: { detail } });

  function syncStatus(r: MockRun) {
    const l = live.get(r.id);
    if (!l) return;
    const p = progressFor(r, l, clock());
    r.status = p.status;
    if (p.status === "complete" && r.scorings.length === 0) {
      r.quality = { generate: 0.3, adjudication: 0.1, extract: 0 };
      r.scorings = [{ id: `s-${r.id}-1`, judge_id: "claude-opus-5-6", scorer_version: "kmeval-scorer 1.0", created_at: NOW, current: true }];
    }
  }

  const transport: Transport = async (method, rawPath, body) => {
    const url = new URL(rawPath, "http://mock.local");
    const path = url.pathname;
    const q = url.searchParams;
    const seg = path.split("/").filter(Boolean); // ["api", ...]
    runs.forEach(syncStatus);
    const find = (id: string) => runs.find((r) => r.id === id);

    if (method === "POST" && path === "/api/login") return ok({ ok: true });
    if (method === "GET" && path === "/api/registry") return ok(REGISTRY);
    if (method === "GET" && path === "/api/packs") return ok(PACKS);
    if (method === "GET" && seg[1] === "packs" && seg[2]) {
      const m = packManifest(decodeURIComponent(seg[2]));
      return m ? ok(m) : err(404, "No such pack.");
    }
    if (method === "POST" && path === "/api/preflight") {
      const b = body as PreflightRequest;
      if (!b.endpoint_url) return err(422, "Enter the endpoint URL.");
      await new Promise((res) => setTimeout(res, 700));
      return ok(preflightFor(b.candidate_model, b.endpoint_url));
    }
    if (method === "GET" && path === "/api/compare") {
      const ids = (q.get("runs") ?? "").split(",").filter(Boolean);
      if (ids.length < 2 || ids.length > 3) return err(422, "Pick two or three runs.");
      if (ids.some((id) => !find(id))) return err(404, "One of the runs no longer exists.");
      return ok(compare(runs, ids, q.get("reference") ?? ids[0]));
    }
    if (seg[1] !== "runs") return err(404, `No mock route for ${method} ${path}.`);

    if (seg.length === 2) {
      if (method === "GET") {
        const saved = q.get("saved");
        const term = (q.get("q") ?? "").toLowerCase();
        let list = runs.slice().sort((a, b) => b.created_at - a.created_at);
        if (saved === "1") list = list.filter((r) => r.saved);
        if (saved === "0") list = list.filter((r) => !r.saved);
        if (term)
          list = list.filter((r) =>
            [r.name, r.model_name, r.quantization, r.candidate_model, r.description].some((f) => f?.toLowerCase().includes(term)),
          );
        return ok(list.map(summary));
      }
      if (method === "POST") {
        const b = body as CreateRunRequest;
        if (!b.model_name || !b.endpoint_url || !b.candidate_model) return err(422, "Model name, endpoint URL and model at that URL are required.");
        if (!b.suites.length) return err(422, "Pick at least one endpoint to evaluate.");
        const id = `r-new${++seq}`;
        const r: MockRun = {
          id,
          created_at: NOW + seq,
          status: "queued",
          model_name: b.model_name,
          quantization: b.quantization,
          candidate_model: b.candidate_model,
          suites: b.suites as SuiteId[],
          pack_ids: Object.fromEntries(b.suites.map((s) => [s, `${s}-v3`])),
          km_sha: runs[2].km_sha,
          saved: false,
          name: null,
          description: null,
          headline: null,
          preflight: b.preflight ?? null,
          // As the server (v1.1 C1, v1.3 B1): one RUN-ANYWAY row per suite run despite a blocking preflight.
          deviations: (b.run_anyway ?? []).map((s) => ({
            id: "RUN-ANYWAY",
            suite: s,
            title: `Ran ${REGISTRY.suites[s].endpoint} although the preflight blocked it`,
            reason: `The user chose to run ${REGISTRY.suites[s].endpoint} anyway; its results may not reflect production.`,
          })),
          scorings: [],
          quality: {},
        };
        runs.unshift(r);
        live.set(id, { startedAt: clock() + 1500 - 60000, pausedAt: null, pausedMs: 0, cancelled: false });
        return ok({ id });
      }
    }
    const r = find(decodeURIComponent(seg[2]));
    if (!r) return err(404, "This run does not exist (it may have been deleted).");
    const action = seg[3];
    if (!action) {
      if (method === "GET") return ok(detail(r));
      if (method === "DELETE") {
        runs.splice(runs.indexOf(r), 1);
        live.delete(r.id);
        return ok({ ok: true });
      }
    }
    if (method === "GET" && action === "progress") return ok(progressFor(r, live.get(r.id), clock()));
    if (method === "POST" && (action === "pause" || action === "resume" || action === "cancel")) {
      const l = live.get(r.id);
      if (!l) return err(409, `The run is ${r.status}; it cannot be ${action}d.`);
      const now = clock();
      if (action === "pause" && !l.pausedAt) l.pausedAt = now;
      if (action === "resume" && l.pausedAt) {
        l.pausedMs += now - l.pausedAt;
        l.pausedAt = null;
      }
      if (action === "cancel") l.cancelled = true;
      return ok({ ok: true });
    }
    if (method === "POST" && action === "save") {
      const b = body as { name: string; description: string };
      if (!b.name?.trim()) return err(422, "A saved run needs a name.");
      const n = countWords(b.description ?? "");
      if (n > 100) return err(422, `The description has ${n} words; the limit is 100.`);
      r.saved = true;
      r.name = b.name.trim();
      r.description = b.description.trim();
      return ok(summary(r));
    }
    if (method === "POST" && action === "rescore") return ok({ scoring_id: `s-${r.id}-${r.scorings.length + 1}` });
    if (method === "GET" && action === "results") {
      if (!r.scorings.length) return err(409, "This run has no finished scoring yet.");
      return ok(results(r));
    }
    if (method === "GET" && action === "items") {
      if (seg[4] && seg[5]) {
        const d = itemDetail(r, seg[4] as SuiteId, decodeURIComponent(seg[5]));
        return d ? ok(d) : err(404, "No such item.");
      }
      const suite = (q.get("suite") ?? r.suites[0]) as SuiteId;
      let list = items(r, suite);
      for (const k of ["language", "topic", "family"] as const) {
        const v = q.get(k);
        if (v) list = list.filter((x) => x[k] === v);
      }
      const issue = q.get("issue");
      if (issue) list = list.filter((x) => x.issues.includes(issue));
      const page = Number(q.get("page") ?? 1);
      const size = Number(q.get("page_size") ?? PAGE_SIZE);
      return ok({ items: list.slice((page - 1) * size, page * size), total: list.length, page, page_size: size });
    }
    return err(404, `No mock route for ${method} ${path}.`);
  };
  return transport;
}

export const mockTransport: Transport = createMockServer();
