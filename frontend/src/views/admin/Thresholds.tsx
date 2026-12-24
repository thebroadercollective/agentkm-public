// Thresholds editor admin tab (Wave 6a Task B8; Design §11, M18, Global
// constraint 7). The ONLY sanctioned mutation of `km.config`: an admin reads
// the admin-editable rows and edits a value through the audited PUT route.
// Client-side type/range validation MIRRORS km.api.config.validate_config_value
// (keep the two in lockstep); a change-note is required; a Modal confirms; the
// row's updated_by/at + source (db edit vs toml seed) surface the audit trail.
import { useCallback, useEffect, useMemo, useState } from "react";

import { ApiError, listAdminConfig, updateAdminConfig } from "../../api/client";
import { Badge, Button, EmptyState, Modal, Spinner, StatusLine, Table } from "../../components/ui";
import type { ConfigRow } from "../../api/types";
import styles from "./Thresholds.module.css";

// --- Client-side validation mirror -----------------------------------------
// Mirror of km.api.config._INT_ZERO_OK: the two admin-editable int keys where 0
// is a documented, valid setting (else ints are strictly positive). Keep in sync
// with the backend — a drift here only ever produces a redundant client block;
// the server stays authoritative (a stale-permissive client still 422s server-side).
export const INT_ZERO_OK = new Set(["synth.lint_regen_max", "synth.diff_claim_delta_max"]);

export interface ParseResult {
  ok: boolean;
  value?: unknown;
  error?: string;
}

/**
 * Coerce + range-check a raw editor string against its stored `value_type`,
 * mirroring the backend's `validate_config_value`: float in [0, 1]; int strictly
 * positive (>= 0 for the INT_ZERO_OK keys); bool is true/false; string passes;
 * json must parse. Returns the coerced value or a human error — the SAME range
 * message shape the server would return, so a client block reads like a 422.
 */
export function parseConfigInput(key: string, raw: string, valueType: string): ParseResult {
  const trimmed = raw.trim();
  switch (valueType) {
    case "bool":
      if (trimmed === "true") return { ok: true, value: true };
      if (trimmed === "false") return { ok: true, value: false };
      return { ok: false, error: `${key}: expected bool (true or false)` };
    case "int": {
      if (!/^-?\d+$/.test(trimmed)) return { ok: false, error: `${key}: expected an integer` };
      const n = Number(trimmed);
      const min = INT_ZERO_OK.has(key) ? 0 : 1;
      if (n < min) return { ok: false, error: `${key}: int must be >= ${min} (got ${n})` };
      return { ok: true, value: n };
    }
    case "float": {
      if (trimmed === "" || Number.isNaN(Number(trimmed))) {
        return { ok: false, error: `${key}: expected a number` };
      }
      const f = Number(trimmed);
      if (!(f >= 0 && f <= 1))
        return { ok: false, error: `${key}: float must be in [0, 1] (got ${f})` };
      return { ok: true, value: f };
    }
    case "string":
      return { ok: true, value: raw };
    default:
      // json (arrays-of-tables, maps): structural parse only, no range.
      try {
        return { ok: true, value: JSON.parse(trimmed) as unknown };
      } catch {
        return { ok: false, error: `${key}: expected valid JSON` };
      }
  }
}

// --- Rendering helpers ------------------------------------------------------

function renderValue(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "string") return v;
  return JSON.stringify(v);
}

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function typeHint(key: string, valueType: string): string {
  switch (valueType) {
    case "float":
      return "Number in [0, 1].";
    case "int":
      return INT_ZERO_OK.has(key) ? "Integer ≥ 0." : "Integer ≥ 1.";
    case "bool":
      return "true or false.";
    case "string":
      return "Text.";
    default:
      return "Valid JSON.";
  }
}

interface EditState {
  row: ConfigRow;
  raw: string;
  note: string;
  busy: boolean;
  error: string | null;
}

export function Thresholds() {
  const [rows, setRows] = useState<ConfigRow[] | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [edit, setEdit] = useState<EditState | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  const load = useCallback(async () => {
    setRows(null);
    setError(null);
    setForbidden(false);
    try {
      setRows(await listAdminConfig());
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(`Couldn't load config: ${describeError(e)}`);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const openEdit = (row: ConfigRow) => {
    setSaved(null);
    setEdit({ row, raw: renderValue(row.effective_value), note: "", busy: false, error: null });
  };
  const closeEdit = () => {
    setEdit((e) => (e?.busy ? e : null));
  };

  const submitEdit = useCallback(async () => {
    if (!edit) return;
    const parsed = parseConfigInput(edit.row.key, edit.raw, edit.row.value_type);
    if (!parsed.ok) {
      setEdit({ ...edit, error: parsed.error ?? "Invalid value." });
      return;
    }
    if (!edit.note.trim()) {
      setEdit({ ...edit, error: "A change note is required — it is written to the audit log." });
      return;
    }
    setEdit({ ...edit, busy: true, error: null });
    try {
      const updated = await updateAdminConfig(edit.row.key, parsed.value, edit.note.trim());
      setRows((prev) => (prev ? prev.map((r) => (r.key === updated.key ? updated : r)) : prev));
      setSaved(`Saved ${updated.key}. The change is recorded in the audit log.`);
      setEdit(null);
    } catch (e) {
      // 422 (type/range) and any other server refusal surface inline in the dialog.
      setEdit((cur) => (cur ? { ...cur, busy: false, error: describeError(e) } : cur));
    }
  }, [edit]);

  const columns = useMemo(
    () => [
      {
        key: "key",
        header: "Key",
        render: (r: ConfigRow) => (
          <div className={styles.keyCell}>
            <code className={styles.key}>{r.key}</code>
            <span className={styles.desc}>{r.description}</span>
          </div>
        ),
      },
      {
        key: "value",
        header: "Effective value",
        render: (r: ConfigRow) => (
          <code className={styles.value}>{renderValue(r.effective_value)}</code>
        ),
      },
      {
        key: "type",
        header: "Type",
        render: (r: ConfigRow) => (
          <Badge tone="neutral" title={typeHint(r.key, r.value_type)}>
            {r.value_type}
          </Badge>
        ),
      },
      {
        key: "source",
        header: "Source",
        render: (r: ConfigRow) =>
          r.source === "db" ? (
            <div className={styles.audit}>
              <Badge tone="accent">edited</Badge>
              <span className={styles.auditMeta}>
                {r.updated_by ?? "—"}
                {r.updated_at ? ` · ${r.updated_at.slice(0, 10)}` : ""}
              </span>
            </div>
          ) : (
            <Badge tone="neutral" title="Untouched km.toml seed default">
              toml default
            </Badge>
          ),
      },
      {
        key: "action",
        header: "",
        align: "right" as const,
        render: (r: ConfigRow) => (
          <Button size="sm" variant="secondary" onClick={() => openEdit(r)}>
            Edit…
          </Button>
        ),
      },
    ],
    [],
  );

  if (forbidden) {
    return (
      <section className={styles.page}>
        <h2 className={styles.h2}>Thresholds</h2>
        <EmptyState
          tone="error"
          title="Admin role required"
          description="Reading and editing runtime thresholds is restricted to administrators."
        />
      </section>
    );
  }

  return (
    <section className={styles.page}>
      <h2 className={styles.h2}>Thresholds</h2>
      <p className={styles.lede}>
        The only sanctioned way to change runtime config. Every edit is recorded in the audit log
        with your name, a required note, and a timestamp — <code>km.toml</code> stays the seeded
        default, and an edited row overrides it until reverted.
      </p>

      {saved && <StatusLine tone="ok">{saved}</StatusLine>}

      {error && (
        <EmptyState
          tone="error"
          title="Couldn't load config"
          description={error}
          action={{ label: "Retry", onClick: () => void load() }}
        />
      )}

      {!error && rows === null && <Spinner label="Loading config" />}

      {!error && rows !== null && rows.length === 0 && (
        <EmptyState
          title="No editable thresholds"
          description="No admin-editable config keys are seeded."
        />
      )}

      {!error && rows !== null && rows.length > 0 && (
        <Table
          columns={columns}
          rows={rows}
          rowKey={(r) => r.key}
          caption="Admin-editable config"
        />
      )}

      <Modal
        open={edit !== null}
        onClose={closeEdit}
        title={edit ? `Edit ${edit.row.key}` : "Edit config"}
        footer={
          edit && (
            <>
              <Button variant="ghost" onClick={closeEdit} disabled={edit.busy}>
                Cancel
              </Button>
              <Button variant="primary" onClick={() => void submitEdit()} disabled={edit.busy}>
                {edit.busy ? "Saving…" : "Save and audit"}
              </Button>
            </>
          )
        }
      >
        {edit && (
          <div className={styles.form}>
            <p className={styles.formDesc}>{edit.row.description}</p>
            <div className={styles.formMeta}>
              <Badge tone="neutral">{edit.row.value_type}</Badge>
              <span className={styles.hint}>{typeHint(edit.row.key, edit.row.value_type)}</span>
            </div>

            <label className={styles.field}>
              New value
              {edit.row.value_type === "bool" ? (
                <select
                  value={edit.raw}
                  onChange={(ev) => setEdit({ ...edit, raw: ev.target.value, error: null })}
                >
                  <option value="true">true</option>
                  <option value="false">false</option>
                </select>
              ) : (
                <input
                  type="text"
                  value={edit.raw}
                  onChange={(ev) => setEdit({ ...edit, raw: ev.target.value, error: null })}
                  aria-label="New value"
                />
              )}
            </label>

            <label className={styles.field}>
              Change note (required — written to the audit log)
              <textarea
                value={edit.note}
                onChange={(ev) => setEdit({ ...edit, note: ev.target.value, error: null })}
                rows={3}
                placeholder="Why is this threshold changing?"
                aria-label="Change note"
              />
            </label>

            {edit.error && <StatusLine tone="error">{edit.error}</StatusLine>}
          </div>
        )}
      </Modal>
    </section>
  );
}
