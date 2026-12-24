// OI-1346: the ONE module that reads the routes for what each endpoint serves (src/km/api/endpoints.py; admin-only).
// The model and the settings are the administrator's statement; no route here reads an engine host.
//   GET  /admin/endpoints                     -> EndpointsView
//   GET  /admin/endpoints/{endpoint}/history  -> EndpointHistoryRow[] (newest first)
//   POST /admin/endpoints/{endpoint}/model    -> EndpointStated (one audit row; what `km models state` does)
//   POST /admin/endpoints/{endpoint}/cap      -> EndpointStated (one audit row; what `km serve-arrangement set` does)
// `seen_at` is the time of the statement the page showed (null = none): a newer one is a 409 and nothing is recorded.
import { api } from "./client";

export interface StatedModel {
  model: string | null;
  /** An old record entry the system once read off an engine: shown, never followed until it is stated. */
  read_not_stated: string | null;
  served_name: string | null;
  max_model_len: number | null;
  prefix_caching: boolean | null;
  reasoning_default: boolean | null;
  at: string | null;
  by: string | null;
  source: string | null;
}

export interface StatedCap {
  /** stated: the statement is the limit; lower_of: it can only lower km.toml's; fixed: km.toml's, not stated here. */
  rule: "stated" | "lower_of" | "fixed";
  fixed: number | null;
  stated: number | null;
  at: string | null;
  by: string | null;
  source: string | null;
  /** What the dispatcher applies now; null when it does not serve this endpoint now or was not read. */
  running: number | null;
  reload_needed: boolean;
  /** The number was stated for another model: it has to be stated again. */
  restate: boolean;
  consequence: string;
}

export interface EndpointEffect {
  tone: "blocked" | "warn" | "info";
  text: string;
}

/** Something the system does by itself in some languages, approved for ONE model: another one stops it there. */
export interface EndpointApproval {
  what: "merge" | "conflicts";
  model: string;
  languages: string[];
}

export interface EndpointRow {
  endpoint: string;
  purpose: string;
  /** Served in the phase the system is in now. */
  active: boolean;
  phases: string[];
  model: StatedModel;
  cap: StatedCap;
  effects: EndpointEffect[];
  /** null: it could not be read. */
  approvals: EndpointApproval[] | null;
  /** An outside service: the model's name is the one in the gateway's route. */
  external: boolean;
  model_consequence: string[];
  reload_command: string;
  host_check: { allowed: boolean; how: string | null };
}

export interface EndpointsView {
  phase: string;
  model_record: { state: string; fault: string | null };
  cap_record: { state: string; fault: string | null };
  dispatcher_read: boolean;
  cap_limit: number;
  host_checks_allowed: boolean;
  endpoints: EndpointRow[];
}

export interface EndpointStated {
  audit_id: number;
  view: EndpointsView;
}

export interface ModelStatementBody {
  model: string;
  served_name: string | null;
  max_model_len: number | null;
  prefix_caching: boolean | null;
  reasoning_default: boolean | null;
  source: string;
  seen_at: string | null;
}

export interface CapStatementBody {
  max_num_seqs: number;
  ruling: string | null;
  source: string;
  seen_at: string | null;
  /** The time of the MODEL statement shown: the number is recorded for the model stated now. */
  seen_model_at: string | null;
}

export interface HistoryValue {
  parallel_requests?: number;
  model?: string | null;
  served_name?: string | null;
  max_model_len?: number | null;
  prefix_caching?: boolean | null;
  reasoning_default?: boolean | null;
}

export interface EndpointHistoryRow {
  audit_id: number;
  at: string;
  by: string;
  kind: "model" | "cap";
  old: HistoryValue | null;
  new: HistoryValue | null;
  source: string | null;
}

const path = (endpoint: string) => `/admin/endpoints/${encodeURIComponent(endpoint)}`;

export function getEndpoints(): Promise<EndpointsView> {
  return api<EndpointsView>("/admin/endpoints");
}

export function getEndpointHistory(endpoint: string): Promise<EndpointHistoryRow[]> {
  return api<EndpointHistoryRow[]>(`${path(endpoint)}/history`);
}

export function stateEndpointModel(
  endpoint: string,
  body: ModelStatementBody,
): Promise<EndpointStated> {
  return api<EndpointStated>(`${path(endpoint)}/model`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function stateEndpointCap(
  endpoint: string,
  body: CapStatementBody,
): Promise<EndpointStated> {
  return api<EndpointStated>(`${path(endpoint)}/cap`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}
