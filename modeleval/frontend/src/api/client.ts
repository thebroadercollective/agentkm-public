// Typed client for API-CONTRACT.md v1. One transport function carries every call, so the mock layer
// (`?mock=1` or VITE_MOCK=1) and tests can swap it without touching the views.
import type {
  Compare,
  CreateRunRequest,
  ItemDetail,
  ItemPage,
  ItemQuery,
  PackManifest,
  PackSummary,
  PreflightReport,
  PreflightRequest,
  Progress,
  Registry,
  Results,
  RunDetail,
  RunSummary,
  SuiteId,
} from "./types";

export interface TransportResponse {
  status: number;
  body: unknown;
}

export type Transport = (method: string, path: string, body?: unknown) => Promise<TransportResponse>;

export class ApiError extends Error {
  status: number;
  detail: string;
  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
    this.detail = detail;
  }
}

export const UNAUTHORIZED_EVENT = "kmeval:unauthorized";

const fetchTransport: Transport = async (method, path, body) => {
  const res = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let parsed: unknown = null;
  const text = await res.text();
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = { detail: text };
    }
  }
  return { status: res.status, body: parsed };
};

const MOCK_KEY = "kmeval-mock";

/** True when the mock layer serves every call (no request leaves the browser). */
export function mockEnabled(): boolean {
  if (import.meta.env.VITE_MOCK === "1") return true;
  if (typeof window === "undefined") return false;
  const flag = new URLSearchParams(window.location.search).get("mock");
  try {
    if (flag === "1") window.sessionStorage.setItem(MOCK_KEY, "1");
    if (flag === "0") window.sessionStorage.removeItem(MOCK_KEY);
    return window.sessionStorage.getItem(MOCK_KEY) === "1";
  } catch {
    return flag === "1";
  }
}

let transport: Transport | null = null;

async function defaultTransport(): Promise<Transport> {
  if (mockEnabled()) {
    const mod = await import("./mock/server");
    return mod.mockTransport;
  }
  return fetchTransport;
}

/** Tests and the mock bootstrap install a transport; null restores the default. */
export function setTransport(t: Transport | null): void {
  transport = t;
}

function detailOf(body: unknown, status: number): string {
  if (body && typeof body === "object" && "detail" in body) {
    const d = (body as { detail: unknown }).detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d)) {
      // FastAPI validation errors: [{msg, loc}]
      return d
        .map((e) => (e && typeof e === "object" && "msg" in e ? String(e.msg) : String(e)))
        .join("; ");
    }
  }
  return `Request failed (HTTP ${status}).`;
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const t = transport ?? (await defaultTransport());
  const res = await t(method, path, body);
  if (res.status === 401 && typeof window !== "undefined") {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
  if (res.status < 200 || res.status >= 300) throw new ApiError(res.status, detailOf(res.body, res.status));
  return res.body as T;
}

function qs(params: Record<string, string | number | undefined | null>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}

export const api = {
  login: (password: string) => call<unknown>("POST", "/api/login", { password }),
  registry: () => call<Registry>("GET", "/api/registry"),
  packs: () => call<PackSummary[]>("GET", "/api/packs"),
  pack: (id: string) => call<PackManifest>("GET", `/api/packs/${encodeURIComponent(id)}`),
  preflight: (req: PreflightRequest) => call<PreflightReport>("POST", "/api/preflight", req),
  createRun: (req: CreateRunRequest) => call<{ id: string }>("POST", "/api/runs", req),
  runs: (opts: { saved?: boolean; q?: string } = {}) =>
    call<RunSummary[]>(
      "GET",
      `/api/runs${qs({ saved: opts.saved === undefined ? undefined : opts.saved ? 1 : 0, q: opts.q })}`,
    ),
  run: (id: string) => call<RunDetail>("GET", `/api/runs/${encodeURIComponent(id)}`),
  progress: (id: string) => call<Progress>("GET", `/api/runs/${encodeURIComponent(id)}/progress`),
  pause: (id: string) => call<unknown>("POST", `/api/runs/${encodeURIComponent(id)}/pause`),
  resume: (id: string) => call<unknown>("POST", `/api/runs/${encodeURIComponent(id)}/resume`),
  cancel: (id: string) => call<unknown>("POST", `/api/runs/${encodeURIComponent(id)}/cancel`),
  save: (id: string, name: string, description: string) =>
    call<unknown>("POST", `/api/runs/${encodeURIComponent(id)}/save`, { name, description }),
  remove: (id: string) => call<unknown>("DELETE", `/api/runs/${encodeURIComponent(id)}`),
  rescore: (id: string) =>
    call<{ scoring_id: string }>("POST", `/api/runs/${encodeURIComponent(id)}/rescore`),
  results: (id: string, scoring = "current") =>
    call<Results>("GET", `/api/runs/${encodeURIComponent(id)}/results${qs({ scoring })}`),
  items: (id: string, q: ItemQuery) =>
    call<ItemPage>("GET", `/api/runs/${encodeURIComponent(id)}/items${qs({ ...q, scoring: q.scoring === "current" ? undefined : q.scoring })}`),
  item: (id: string, suite: SuiteId, unitId: string, scoring?: string) =>
    call<ItemDetail>(
      "GET",
      `/api/runs/${encodeURIComponent(id)}/items/${suite}/${encodeURIComponent(unitId)}${qs({ scoring: scoring === "current" ? undefined : scoring })}`,
    ),
  compare: (runs: string[], reference: string) =>
    call<Compare>("GET", `/api/compare${qs({ runs: runs.join(","), reference })}`),
};
