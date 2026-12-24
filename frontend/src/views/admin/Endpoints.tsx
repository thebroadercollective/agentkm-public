// Models admin tab (OI-1346; owner R-147-283 D5, R-147-264, R-147-285): what each endpoint serves.
//
// The administrator STATES the model and the serve settings; the system never finds them out by itself. This screen
// lists every endpoint with what is stated, by whom and when, says what is not stated and what that stops, and takes a
// new statement. It reads no engine. The statement runs the same code as the commands, and is recorded in the audit
// log. Whether the system may check a host directly is shown and explained, never changed here (it is a km.toml
// setting). Like every admin screen it never acts on a running service: the dispatcher's re-read is a command to run.
import { useCallback, useEffect, useId, useState } from "react";
import type { ReactElement, ReactNode } from "react";
import { cloneElement } from "react";

import { ApiError } from "../../api/client";
import {
  getEndpointHistory,
  getEndpoints,
  stateEndpointCap,
  stateEndpointModel,
  type EndpointApproval,
  type EndpointHistoryRow,
  type EndpointRow,
  type EndpointsView,
  type HistoryValue,
} from "../../api/servedEndpoints";
import { CopyCommand } from "../../components/CopyCommand";
import { formatChromeDateTime } from "../../components/chromeLocale";
import { Badge, Button, EmptyState, Modal, Spinner, StatusLine } from "../../components/ui";
import styles from "./Endpoints.module.css";

const NOT_STATED = "not stated";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function onOff(v: boolean | null | undefined): string {
  return v === null || v === undefined ? NOT_STATED : v ? "on" : "off";
}

function tokens(v: number | null | undefined): string {
  return v === null || v === undefined ? NOT_STATED : `${v.toLocaleString("en")} tokens`;
}

/** "cli:ai" is a statement made with the command line; everything else is a user of this app. */
export function byWhom(by: string | null): string {
  if (!by) return "unknown";
  return by.startsWith("cli:") ? `${by.slice(4)} (command line)` : by;
}

function when(at: string | null): string {
  return formatChromeDateTime(at) ?? "unknown time";
}

// --- The form's rules (pure) --------------------------------------------------------------------

export interface Draft {
  model: string;
  window: string;
  caching: "" | "on" | "off";
  reasoning: "" | "on" | "off";
  served: string;
  cap: string;
  ruling: string;
  source: string;
}

const flag = (v: boolean | null): "" | "on" | "off" => (v === null ? "" : v ? "on" : "off");
const unflag = (v: "" | "on" | "off"): boolean | null => (v === "" ? null : v === "on");

export function draftOf(row: EndpointRow): Draft {
  return {
    model: row.model.model ?? row.model.read_not_stated ?? "",
    window: row.model.max_model_len === null ? "" : String(row.model.max_model_len),
    caching: flag(row.model.prefix_caching),
    reasoning: flag(row.model.reasoning_default),
    served: row.model.served_name ?? "",
    cap: row.cap.stated === null ? "" : String(row.cap.stated),
    ruling: "",
    source: "",
  };
}

export interface Plan {
  /** The model statement is new, different, or the whole statement is made again unchanged. */
  model: boolean;
  /** The parallel requests are new or different (they are also stated again when the server says so). */
  cap: boolean;
  /** Nothing differs from the record. */
  same: boolean;
}

export function planOf(row: EndpointRow, d: Draft): Plan {
  const was = draftOf(row);
  const modelDirty =
    (row.model.model === null && d.model.trim() !== "") ||
    (row.model.model !== null && d.model.trim() !== row.model.model) ||
    d.window.trim() !== was.window ||
    d.caching !== was.caching ||
    d.reasoning !== was.reasoning ||
    (d.served.trim() !== was.served && d.served.trim() !== "");
  const cap = row.cap.rule !== "fixed" && d.cap.trim() !== was.cap;
  const same = !modelDirty && !cap && !row.cap.restate;
  return { model: modelDirty || (same && row.model.model !== null), cap, same };
}

const WHOLE = /^[1-9]\d*$/;

/** The first thing wrong with the draft, or null. The server checks again and decides. */
export function draftProblem(row: EndpointRow, d: Draft, limit: number): string | null {
  const plan = planOf(row, d);
  if (plan.model && !d.model.trim()) return "Name the model.";
  if (/\s/.test(d.model.trim())) return "A model name has no spaces in it.";
  if (d.window.trim() && !WHOLE.test(d.window.trim()))
    return "The context window is a whole number of tokens, for example 98304.";
  if (plan.cap && !d.cap.trim())
    return "A stated number of parallel requests cannot be taken back, only changed.";
  if (plan.cap && !WHOLE.test(d.cap.trim())) return "Parallel requests is a whole number above 0.";
  if (plan.cap && Number(d.cap) > limit && !d.ruling.trim())
    return `More than ${limit} parallel requests needs the number of the ruling that allows it.`;
  if (!plan.model && !plan.cap && !row.cap.restate) return "Nothing is filled in yet.";
  if (!d.source.trim()) return "Say where this statement comes from. It is kept in the audit log.";
  return null;
}

/** After somebody else's statement: what the person has not touched takes the new record, what they typed stays. */
export function rebase(d: Draft, was: Draft, now: Draft): Draft {
  const out = { ...d };
  for (const k of ["model", "window", "served", "cap"] as const)
    if (d[k] === was[k]) out[k] = now[k];
  if (d.caching === was.caching) out.caching = now.caching;
  if (d.reasoning === was.reasoning) out.reasoning = now.reasoning;
  return out;
}

const groups = (n: number) => `${n} language group${n === 1 ? "" : "s"}`;

function approvalWord(a: EndpointApproval, row: EndpointRow, typed: string): string {
  const what = a.what === "merge" ? "Merging of names" : "Judging of conflicting facts";
  const where = groups(a.languages.length);
  if (a.model === typed)
    return row.active
      ? `${what} starts again in ${where}.`
      : `${what} goes on in ${where} with this model.`;
  if (a.model !== row.model.model)
    return `${what} does not go on in ${where} with this model. It was approved there for ${a.model}.`;
  return (
    `${what} stops in ${where} until it is approved for the new model. ` +
    `Stating ${a.model} again brings it back. Pairs already answered are asked again.`
  );
}

/** What typing another model than the recorded one stops (or starts again), said before it is recorded. */
export function modelWarnings(row: EndpointRow, typed: string): string[] {
  const model = typed.trim();
  if (model === "" || model === row.model.model) return [];
  if (row.approvals === null)
    return [
      "Whether this stops merging of names could not be read. Load this page again before you record it.",
    ];
  return row.approvals.map((a) => approvalWord(a, row, model));
}

// --- Table cells --------------------------------------------------------------------------------

function ModelCell({ row }: { row: EndpointRow }) {
  const m = row.model;
  if (m.model === null) {
    return (
      <div className={styles.stack}>
        <span className={styles.missing}>Not stated</span>
        {m.read_not_stated && (
          <span className={styles.meta}>
            An old entry names {m.read_not_stated}. The system once read it off the engine; it is
            not followed until you state it.
          </span>
        )}
      </div>
    );
  }
  return (
    <div className={styles.stack}>
      <code className={styles.model}>{m.model}</code>
      <span className={styles.meta}>
        {when(m.at)}, {byWhom(m.by)}
      </span>
    </div>
  );
}

function capText(row: EndpointRow): string {
  const { rule, stated, fixed } = row.cap;
  if (rule === "fixed") return `${fixed ?? "?"} (set in km.toml)`;
  if (rule === "lower_of" && fixed !== null && stated !== null && stated > fixed)
    return `${stated}; km.toml's lower ${fixed} is used`;
  return String(stated);
}

function SettingsCell({ row }: { row: EndpointRow }) {
  const c = row.cap;
  const m = row.model;
  const missing = [
    c.rule !== "fixed" && c.stated === null && "parallel requests",
    m.max_model_len === null && "context window",
    m.prefix_caching === null && "prefix caching",
    m.reasoning_default === null && "reasoning by default",
  ].filter((x) => typeof x === "string");
  return (
    <div className={styles.stack}>
      <ul className={styles.settings}>
        {c.rule === "fixed" || c.stated !== null ? (
          <li>Parallel requests: {capText(row)}</li>
        ) : null}
        {m.max_model_len !== null && <li>Context window: {tokens(m.max_model_len)}</li>}
        {m.prefix_caching !== null && <li>Prefix caching: {onOff(m.prefix_caching)}</li>}
        {m.reasoning_default !== null && (
          <li>Reasoning by default: {onOff(m.reasoning_default)}</li>
        )}
      </ul>
      {missing.length > 0 && (
        <span className={styles.meta}>
          Not stated: {missing.join(", ")}
          {c.rule !== "fixed" && c.stated === null && `. km.toml's ${c.fixed ?? "?"} is used`}
        </span>
      )}
      {c.restate && (
        <span className={styles.warn}>
          The parallel requests were stated for another model. State them again.
        </span>
      )}
      {c.reload_needed && (
        <div className={styles.warn}>
          The dispatcher still uses {c.running}. To make it read the record again, run:
          <CopyCommand command={row.reload_command} />
        </div>
      )}
      {c.at && c.rule !== "fixed" && (
        <span className={styles.meta}>
          Parallel requests stated {when(c.at)}, {byWhom(c.by)}
        </span>
      )}
    </div>
  );
}

function EffectsCell({ row }: { row: EndpointRow }) {
  if (row.effects.length === 0)
    return (
      <span className={styles.meta}>
        {row.model.model === null
          ? "Nothing is stopped. The record just does not say which model this is."
          : "Nothing is stopped."}
      </span>
    );
  return (
    <ul className={styles.effects}>
      {row.effects.map((x) => (
        <li key={x.text}>
          {x.tone !== "info" && (
            <Badge tone={x.tone === "blocked" ? "error" : "warn"}>
              {x.tone === "blocked" ? "Stopped" : "Caution"}
            </Badge>
          )}{" "}
          {x.text}
        </li>
      ))}
    </ul>
  );
}

function EndpointsTable({
  caption,
  rows,
  onState,
  onHistory,
}: {
  caption: string;
  rows: EndpointRow[];
  onState: (row: EndpointRow) => void;
  onHistory: (row: EndpointRow) => void;
}) {
  // Under 1200px the rows are laid out as blocks, which takes a table's meaning away: the roles below keep it.
  return (
    <table role="table" className={styles.table} aria-label={caption}>
      <thead role="rowgroup">
        <tr role="row">
          <th role="columnheader" scope="col">
            Endpoint
          </th>
          <th role="columnheader" scope="col">
            Model
          </th>
          <th role="columnheader" scope="col">
            Settings
          </th>
          <th role="columnheader" scope="col">
            What this stops
          </th>
          <th role="columnheader" scope="col">
            <span className="visually-hidden">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody role="rowgroup">
        {rows.map((r) => (
          <tr role="row" key={r.endpoint}>
            <td role="cell" data-label="Endpoint">
              <div className={styles.stack}>
                <strong className={styles.name}>{r.endpoint}</strong>
                <span className={styles.meta}>{r.purpose}</span>
              </div>
            </td>
            <td role="cell" data-label="Model">
              <ModelCell row={r} />
            </td>
            <td role="cell" data-label="Settings">
              <SettingsCell row={r} />
            </td>
            <td role="cell" data-label="What this stops">
              <EffectsCell row={r} />
            </td>
            <td role="cell" className={styles.actions}>
              <Button
                size="sm"
                variant={r.model.model === null ? "primary" : "secondary"}
                onClick={() => onState(r)}
                aria-label={`${r.model.model === null ? "State" : "Change"} ${r.endpoint}`}
              >
                {r.model.model === null ? "State" : "Change"}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => onHistory(r)}
                aria-label={`History of ${r.endpoint}`}
              >
                History
              </Button>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// --- The host-check permission (read-only) --------------------------------------------------------

function HostChecks({ view }: { view: EndpointsView }) {
  const permitted = view.endpoints.filter((e) => e.host_check.allowed);
  const named = view.endpoints.filter((e) => e.host_check.how !== null);
  return (
    <section className={styles.box} aria-labelledby="host-checks">
      <h3 id="host-checks" className={styles.h3}>
        May the system ask a host directly?
      </h3>
      {permitted.length === 0 ? (
        <p>
          <strong>No.</strong> The system never contacts the machines that run the models to find
          out what they serve. It relies on what is stated here.
          {!view.host_checks_allowed &&
            named.length > 0 &&
            ` km.toml names ${named.map((e) => e.endpoint).join(", ")}, but the main switch is off.`}
        </p>
      ) : (
        <>
          <p>
            <strong>Yes, for these endpoints only.</strong> A check compares the host with your
            statement and warns. It never changes or refuses anything.
          </p>
          <ul>
            {permitted.map((e) => (
              <li key={e.endpoint}>
                <strong>{e.endpoint}</strong>: {e.host_check.how}
              </li>
            ))}
          </ul>
        </>
      )}
      <details className={styles.details}>
        <summary>How to change this</summary>
        <p>
          It is set in the file km.toml, not on this page. Set the main switch to
          &quot;allowed&quot;, then name each endpoint and how it may be checked:
        </p>
        <pre className={styles.code}>
          {
            '[models]\nengine_reads = "allowed"\n\n[models.host_checks]\nkm-ocr = "the engine\'s own model list"'
          }
        </pre>
        <p>
          Services read km.toml when they start, so restart them afterwards. To forbid all checks
          again, set the switch to &quot;forbidden&quot;.
        </p>
      </details>
    </section>
  );
}

// --- The statement form -----------------------------------------------------------------------------

/** A labelled control with its hint: the hint is the control's description, not part of its name. */
function Field({
  label,
  hint,
  children,
}: {
  label: ReactNode;
  hint?: ReactNode;
  children: ReactElement<{ id?: string; "aria-describedby"?: string }>;
}) {
  const id = useId();
  return (
    <div className={styles.field}>
      <label htmlFor={id}>{label}</label>
      {cloneElement(children, { id, "aria-describedby": hint ? `${id}-hint` : undefined })}
      {hint && (
        <span id={`${id}-hint`} className={styles.hint}>
          {hint}
        </span>
      )}
    </div>
  );
}

interface Saved {
  message: string;
  command: string | null;
}

function StateDialog({
  row,
  limit,
  onClose,
  onView,
  onSaved,
}: {
  row: EndpointRow;
  limit: number;
  onClose: () => void;
  onView: (v: EndpointsView) => void;
  onSaved: (s: Saved) => void;
}) {
  const [d, setD] = useState<Draft>(() => draftOf(row));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = (patch: Partial<Draft>) => {
    setD((prev) => ({ ...prev, ...patch }));
    setError(null);
  };
  const plan = planOf(row, d);
  const warnings = modelWarnings(row, d.model);
  const modelMoves = d.model.trim() !== "" && d.model.trim() !== row.model.model;
  const capAgain =
    !plan.cap &&
    row.cap.rule !== "fixed" &&
    row.cap.stated !== null &&
    (row.cap.restate || modelMoves);
  const overLimit = WHOLE.test(d.cap.trim()) && Number(d.cap) > limit;

  const submit = async () => {
    const problem = draftProblem(row, d, limit);
    if (problem) {
      setError(problem);
      return;
    }
    setBusy(true);
    setError(null);
    const source = d.source.trim();
    let now = row;
    let modelDone = false;
    const adopt = (v: EndpointsView) => {
      onView(v);
      now = v.endpoints.find((e) => e.endpoint === row.endpoint) ?? now;
    };
    try {
      if (plan.model) {
        adopt(
          (
            await stateEndpointModel(row.endpoint, {
              model: d.model.trim(),
              served_name: d.served.trim() || null,
              max_model_len: d.window.trim() ? Number(d.window) : null,
              prefix_caching: unflag(d.caching),
              reasoning_default: unflag(d.reasoning),
              source,
              seen_at: row.model.at,
            })
          ).view,
        );
        modelDone = true;
      }
      // A cap stated for the previous model is stated again with the new one (the server says when that is so).
      const writeCap = plan.cap || (now.cap.restate && d.cap.trim() !== "");
      if (writeCap) {
        adopt(
          (
            await stateEndpointCap(row.endpoint, {
              max_num_seqs: Number(d.cap),
              ruling: d.ruling.trim() || null,
              source,
              seen_at: row.cap.at,
              seen_model_at: now.model.at,
            })
          ).view,
        );
      }
      onSaved({
        message: `Recorded for ${row.endpoint}, and written to the audit log.`,
        command: writeCap && now.active ? now.reload_command : null,
      });
    } catch (e) {
      setError(
        `${modelDone ? "The model was recorded, but the parallel requests were not. " : ""}${describeError(e)}`,
      );
      if (e instanceof ApiError && e.status === 409) {
        try {
          const shown = draftOf(now);
          const fresh = await getEndpoints();
          onView(fresh);
          const theirs = fresh.endpoints.find((x) => x.endpoint === row.endpoint);
          if (theirs) setD((prev) => rebase(prev, shown, draftOf(theirs)));
        } catch {
          // the refusal above is what matters; the page can be read again by hand
        }
      }
      setBusy(false);
    }
  };

  return (
    <Modal
      open
      onClose={() => !busy && onClose()}
      title={`What ${row.endpoint} serves`}
      footer={
        <div className={styles.foot}>
          {error && <StatusLine tone="error">{error}</StatusLine>}
          <div className={styles.footButtons}>
            <Button variant="ghost" onClick={onClose} disabled={busy}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => void submit()} disabled={busy}>
              {busy ? "Recording…" : plan.same && plan.model ? "State again, unchanged" : "Record"}
            </Button>
          </div>
        </div>
      }
    >
      <form
        className={styles.form}
        onSubmit={(e) => {
          e.preventDefault();
          if (!busy) void submit();
        }}
      >
        <p className={styles.meta}>
          {row.purpose}.{" "}
          {row.model.model
            ? `Recorded now: ${row.model.model}, ${when(row.model.at)}, ${byWhom(row.model.by)}.`
            : "No model is stated yet."}
        </p>
        <Field
          label="Model"
          hint={
            row.external
              ? "The name in the gateway's route for this outside service, as provider/model-name. Write it exactly."
              : "The full name of the weights, with the quantization if it has one. Write it exactly: the system compares it letter by letter."
          }
        >
          <input
            type="text"
            value={d.model}
            onChange={(e) => set({ model: e.target.value })}
            autoCapitalize="off"
            autoCorrect="off"
            spellCheck={false}
            placeholder={row.external ? "provider/model-name" : "maker/model-name"}
          />
        </Field>
        <div
          className={warnings.length > 0 ? styles.consequenceWarn : styles.consequence}
          role="note"
          aria-label="What happens when you record this"
        >
          <strong>What happens when you record this</strong>
          <ul aria-live="polite">
            {warnings.map((t) => (
              <li key={t} className={styles.stops}>
                {t}
              </li>
            ))}
            {plan.model && row.model_consequence.map((t) => <li key={t}>{t}</li>)}
            {capAgain && (
              <li>
                If the {row.cap.stated} parallel requests were stated for another model, they are
                stated again for this one.
              </li>
            )}
            {(plan.cap || capAgain) && <li>{row.cap.consequence}</li>}
            <li>The engine itself is not contacted or changed.</li>
          </ul>
        </div>
        {row.cap.rule !== "fixed" && (
          <Field
            label="Parallel requests"
            hint="How many requests the engine takes at the same time (its max-num-seqs)."
          >
            <input
              type="text"
              inputMode="numeric"
              value={d.cap}
              onChange={(e) => set({ cap: e.target.value })}
            />
          </Field>
        )}
        {row.cap.rule !== "fixed" && overLimit && (
          <Field label={`Ruling that allows more than ${limit}`}>
            <input
              type="text"
              value={d.ruling}
              onChange={(e) => set({ ruling: e.target.value })}
              placeholder="R-142-98"
            />
          </Field>
        )}
        <Field
          label="Context window, in tokens"
          hint="Leave it empty if you do not want to state it."
        >
          <input
            type="text"
            inputMode="numeric"
            value={d.window}
            onChange={(e) => set({ window: e.target.value })}
          />
        </Field>
        <div className={styles.pair}>
          <Field label="Prefix caching" hint="Kept on record. The system does not act on it.">
            <select
              value={d.caching}
              onChange={(e) => set({ caching: e.target.value as Draft["caching"] })}
            >
              <option value="">Not stated</option>
              <option value="on">On</option>
              <option value="off">Off</option>
            </select>
          </Field>
          <Field label="Reasoning by default" hint="Kept on record. The system does not act on it.">
            <select
              value={d.reasoning}
              onChange={(e) => set({ reasoning: e.target.value as Draft["reasoning"] })}
            >
              <option value="">Not stated</option>
              <option value="on">On</option>
              <option value="off">Off</option>
            </select>
          </Field>
        </div>
        <details className={styles.details}>
          <summary>Name the engine answers to</summary>
          <Field
            label="Served name"
            hint={`Only if it differs from ${row.endpoint}. Leaving it empty keeps the recorded name.`}
          >
            <input
              type="text"
              value={d.served}
              onChange={(e) => set({ served: e.target.value })}
              autoCapitalize="off"
              spellCheck={false}
            />
          </Field>
        </details>
        <Field
          label="Where this comes from"
          hint="Your words, or the number of a ruling. Kept with the statement and in the audit log."
        >
          <textarea
            rows={2}
            value={d.source}
            onChange={(e) => set({ source: e.target.value })}
            placeholder="For example: I re-served it this morning with 32 parallel requests."
          />
        </Field>
      </form>
    </Modal>
  );
}

// --- History ----------------------------------------------------------------------------------------

function valueText(v: HistoryValue | null): string {
  if (v === null) return NOT_STATED;
  if (v.parallel_requests !== undefined) return `${v.parallel_requests} parallel requests`;
  const parts = [v.model ?? NOT_STATED];
  if (v.max_model_len) parts.push(`window ${tokens(v.max_model_len)}`);
  if (typeof v.prefix_caching === "boolean")
    parts.push(`prefix caching ${onOff(v.prefix_caching)}`);
  if (typeof v.reasoning_default === "boolean")
    parts.push(`reasoning by default ${onOff(v.reasoning_default)}`);
  return parts.join(", ");
}

function HistoryDialog({ endpoint, onClose }: { endpoint: string; onClose: () => void }) {
  const [rows, setRows] = useState<EndpointHistoryRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    getEndpointHistory(endpoint)
      .then((r) => live && setRows(r))
      .catch((e: unknown) => live && setError(describeError(e)));
    return () => {
      live = false;
    };
  }, [endpoint]);
  return (
    <Modal open onClose={onClose} title={`Statements about ${endpoint}`} size="lg">
      {error && <StatusLine tone="error">Couldn&apos;t load the history: {error}</StatusLine>}
      {!error && rows === null && <Spinner label="Loading the history" />}
      {rows !== null && rows.length === 0 && <p>Nothing has been stated about this endpoint.</p>}
      {rows !== null && rows.length > 0 && (
        <ol className={styles.history}>
          {rows.map((r) => (
            <li key={r.audit_id}>
              <span className={styles.meta}>
                {when(r.at)}, {byWhom(r.by)}
              </span>
              <span className={styles.change}>
                {valueText(r.new)}{" "}
                <span className={styles.meta}>
                  {r.old === null ? "(first statement)" : `(before: ${valueText(r.old)})`}
                </span>
              </span>
              {r.source && <span className={styles.sourceText}>{r.source}</span>}
            </li>
          ))}
        </ol>
      )}
    </Modal>
  );
}

// --- The tab ------------------------------------------------------------------------------------------

export function Endpoints() {
  const [view, setView] = useState<EndpointsView | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [stating, setStating] = useState<string | null>(null);
  const [history, setHistory] = useState<string | null>(null);
  const [saved, setSaved] = useState<Saved | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setView(await getEndpoints());
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(describeError(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (forbidden) {
    return (
      <section className={styles.page}>
        <h2>Models</h2>
        <EmptyState
          tone="error"
          title="Admin role required"
          description="Only an administrator states what the endpoints serve."
        />
      </section>
    );
  }

  const row = view?.endpoints.find((e) => e.endpoint === stating) ?? null;
  const now = view?.endpoints.filter((e) => e.active) ?? [];
  const later = view?.endpoints.filter((e) => !e.active) ?? [];
  const open = (r: EndpointRow) => {
    setSaved(null);
    setStating(r.endpoint);
  };

  return (
    <section className={styles.page}>
      <h2>Models</h2>
      <p className={styles.intro}>
        The system does not find out by itself which model runs behind an endpoint. You state it
        here, with how it is served. State it again whenever you change what an endpoint serves.
        Every statement is kept in the audit log.
      </p>

      {saved && (
        <div>
          <StatusLine tone="ok">{saved.message}</StatusLine>
          {saved.command && (
            <CopyCommand
              label="Now make the dispatcher read the new number. Run this on the server:"
              command={saved.command}
            />
          )}
        </div>
      )}

      {error && (
        <EmptyState
          tone="error"
          title="Couldn't load the endpoints"
          description={error}
          action={{ label: "Retry", onClick: () => void load() }}
        />
      )}
      {!error && view === null && <Spinner label="Loading the endpoints" />}

      {view !== null && (
        <>
          {[view.model_record, view.cap_record].map(
            (r, i) =>
              r.state === "malformed" && (
                <StatusLine key={i} tone="error">
                  {i === 0
                    ? "The record of the models cannot be read, so every model counts as not stated"
                    : "The record of the parallel requests cannot be read, so km.toml's numbers are used"}
                  . Nothing can be stated until the file is moved aside. {r.fault}
                </StatusLine>
              ),
          )}
          {!view.dispatcher_read && (
            <StatusLine tone="warn">
              The dispatcher did not answer, so this page cannot say which numbers of parallel
              requests are in use now.
            </StatusLine>
          )}
          <h3 className={styles.h3}>In use now, for {view.phase}</h3>
          <EndpointsTable
            caption="Endpoints in use now"
            rows={now}
            onState={open}
            onHistory={(r) => setHistory(r.endpoint)}
          />
          {later.length > 0 && (
            <>
              <h3 className={styles.h3}>Not in use now</h3>
              <p className={styles.intro}>
                These serve {[...new Set(later.flatMap((e) => e.phases))].join(" and ")}. State them
                before the system switches to that work: what is listed as stopped is stopped from
                then on.
              </p>
              <EndpointsTable
                caption="Endpoints not in use now"
                rows={later}
                onState={open}
                onHistory={(r) => setHistory(r.endpoint)}
              />
            </>
          )}
          <HostChecks view={view} />
        </>
      )}

      {row !== null && view !== null && (
        <StateDialog
          key={row.endpoint}
          row={row}
          limit={view.cap_limit}
          onClose={() => setStating(null)}
          onView={setView}
          onSaved={(s) => {
            setStating(null);
            setSaved(s);
          }}
        />
      )}
      {history !== null && <HistoryDialog endpoint={history} onClose={() => setHistory(null)} />}
    </section>
  );
}
