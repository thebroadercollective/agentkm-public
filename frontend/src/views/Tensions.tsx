// Tensions dashboard (Wave 6a Task A5; reviewer: admin || can_adjudicate).
// Filters (ttype/status/visibility/min_impact, impact-ordered by the backend
// per Global constraint 9) + every adjudication verb: acknowledge, resolve
// (rationale + citation via a Modal form), mark-irreconcilable,
// suppress-attribute (surfaces the ambiguous-attribute 409), dismiss-spurious,
// promote/demote-visibility. Expansion is single-row (accordion): at most one
// tension is focused at a time, so exactly one AdjudicationActions instance
// (and its keyboard bindings) is ever mounted — see TensionTable's docstring.
// Optimistic local patch + Toast on settle; the server remains the source of
// truth (a full reload follows every action so filtered-out rows disappear,
// e.g. a resolved tension leaving a status=open filter).
import { useCallback, useEffect, useState } from "react";

import {
  ApiError,
  api,
  listTensions,
  markTensionIrreconcilable,
  resolveTension,
  suppressTensionAttribute,
} from "../api/client";
import { AdjudicationActions, type AdjudicationAction } from "../components/AdjudicationActions";
import { TensionTable } from "../components/TensionTable";
import {
  Button,
  EmptyState,
  FilterBar,
  Modal,
  PageHeader,
  Select,
  Spinner,
  Toast,
  type ToastTone,
} from "../components/ui";
import type { Tension, TensionAdjudicationResult, TensionDetail, TensionPole } from "../api/types";
import styles from "./Tensions.module.css";
import { ScopeNote } from "../components/scope/ScopeSelector";

const TTYPES = [
  "",
  "hard",
  "requirement_gap",
  "governance",
  "scope_mismatch",
  "bounds_anomaly",
  "semantic_advisory",
];
const STATUSES = ["", "open", "acknowledged", "resolved", "irreconcilable"];
const VISIBILITIES = ["", "admin", "user"];

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function verbPath(tensionId: string, verb: string): string {
  return `/tensions/${encodeURIComponent(tensionId)}/${verb}`;
}

export function Tensions() {
  const [ttype, setTtype] = useState("");
  const [status, setStatus] = useState("");
  const [visibility, setVisibility] = useState("");
  const [minImpact, setMinImpact] = useState("");

  const [tensions, setTensions] = useState<Tension[]>([]);
  const [expandedPoles, setExpandedPoles] = useState<Record<string, TensionPole[] | undefined>>({});
  const [loading, setLoading] = useState(true);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [busyId, setBusyId] = useState<string | null>(null);
  const [toast, setToast] = useState<{ tone: ToastTone; message: string } | null>(null);

  const [resolveTarget, setResolveTarget] = useState<string | null>(null);
  const [rationale, setRationale] = useState("");
  const [citation, setCitation] = useState("");
  const [resolveBusy, setResolveBusy] = useState(false);
  const [resolveError, setResolveError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const minImpactNum = minImpact.trim() === "" ? undefined : Number(minImpact);
      const rows = await listTensions({
        ttype: ttype || undefined,
        status: status || undefined,
        visibility: visibility || undefined,
        min_impact:
          minImpactNum !== undefined && !Number.isNaN(minImpactNum) ? minImpactNum : undefined,
      });
      setTensions(rows);
      setError(null);
      setForbidden(false);
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(`Tensions fetch failed: ${describeError(e)}`);
    } finally {
      setLoading(false);
    }
  }, [ttype, status, visibility, minImpact]);

  useEffect(() => {
    void load();
  }, [load]);

  // Auto-dismiss the toast.
  useEffect(() => {
    if (!toast) return;
    const id = window.setTimeout(() => setToast(null), 4000);
    return () => window.clearTimeout(id);
  }, [toast]);

  const toggle = useCallback(
    async (tensionId: string) => {
      // Single-row accordion: opening a new row replaces any other expanded
      // row, so at most one AdjudicationActions is ever mounted.
      if (tensionId in expandedPoles) {
        setExpandedPoles({});
        return;
      }
      setExpandedPoles({ [tensionId]: undefined });
      try {
        const detail = await api<TensionDetail>(`/admin/tensions/${encodeURIComponent(tensionId)}`);
        setExpandedPoles({ [tensionId]: detail.poles });
      } catch (e) {
        setError(`Pole fetch failed: ${describeError(e)}`);
        setExpandedPoles({ [tensionId]: [] });
      }
    },
    [expandedPoles],
  );

  const patchTension = useCallback((tensionId: string, patch: Partial<Tension>) => {
    setTensions((prev) => prev.map((t) => (t.tension_id === tensionId ? { ...t, ...patch } : t)));
  }, []);

  const runVerb = useCallback(
    async (
      tensionId: string,
      label: string,
      optimisticPatch: Partial<Tension> | null,
      call: () => Promise<unknown>,
    ) => {
      setBusyId(tensionId);
      const snapshot = tensions;
      if (optimisticPatch) patchTension(tensionId, optimisticPatch);
      try {
        await call();
        setToast({ tone: "ok", message: `${label} succeeded.` });
      } catch (e) {
        setTensions(snapshot);
        if (e instanceof ApiError && e.status === 409) {
          setToast({ tone: "error", message: `Cannot ${label.toLowerCase()}: ${e.message}` });
        } else {
          const msg = e instanceof ApiError ? e.message : describeError(e);
          setToast({ tone: "error", message: `${label} failed: ${msg}` });
        }
      } finally {
        setBusyId(null);
        void load();
      }
    },
    [tensions, patchTension, load],
  );

  const acknowledge = (tensionId: string) =>
    void runVerb(tensionId, "Acknowledge", { status: "acknowledged" }, () =>
      api<TensionAdjudicationResult>(verbPath(tensionId, "acknowledge"), {
        method: "POST",
        body: JSON.stringify({}),
      }),
    );

  const irreconcilable = (tensionId: string) =>
    void runVerb(tensionId, "Mark irreconcilable", { status: "irreconcilable" }, () =>
      markTensionIrreconcilable(tensionId),
    );

  const dismissSpurious = (tensionId: string) =>
    void runVerb(tensionId, "Dismiss as spurious", { dismissed_spurious: true }, () =>
      api<TensionAdjudicationResult>(verbPath(tensionId, "dismiss-spurious"), {
        method: "POST",
        body: JSON.stringify({}),
      }),
    );

  const promoteVisibility = (tensionId: string) =>
    void runVerb(tensionId, "Promote visibility", { visibility: "user" }, () =>
      api<TensionAdjudicationResult>(verbPath(tensionId, "promote-visibility"), {
        method: "POST",
        body: JSON.stringify({}),
      }),
    );

  const demoteVisibility = (tensionId: string) =>
    void runVerb(tensionId, "Demote visibility", { visibility: "admin" }, () =>
      api<TensionAdjudicationResult>(verbPath(tensionId, "demote-visibility"), {
        method: "POST",
        body: JSON.stringify({}),
      }),
    );

  const suppressAttribute = (tensionId: string) =>
    void runVerb(tensionId, "Suppress attribute", null, () => suppressTensionAttribute(tensionId));

  const openResolve = (tensionId: string) => {
    setResolveTarget(tensionId);
    setRationale("");
    setCitation("");
    setResolveError(null);
  };
  const closeResolve = () => {
    if (resolveBusy) return;
    setResolveTarget(null);
  };

  const submitResolve = useCallback(async () => {
    if (!resolveTarget) return;
    if (!rationale.trim() || !citation.trim()) {
      setResolveError("Rationale and citation are both required.");
      return;
    }
    setResolveBusy(true);
    setResolveError(null);
    try {
      await resolveTension(resolveTarget, {
        rationale: rationale.trim(),
        citation: citation.trim(),
      });
      patchTension(resolveTarget, { status: "resolved" });
      setToast({ tone: "ok", message: "Tension resolved." });
      setResolveTarget(null);
      void load();
    } catch (e) {
      setResolveError(e instanceof ApiError ? e.message : describeError(e));
    } finally {
      setResolveBusy(false);
    }
  }, [resolveTarget, rationale, citation, patchTension, load]);

  // Deliberately NOT wrapped in useCallback: it closes over acknowledge/
  // irreconcilable/etc, which are themselves plain (non-memoized) functions
  // re-created every render so they always call the current-render `runVerb`
  // (whose own useCallback deps include `tensions`/`load`). Memoizing this
  // wrapper with a stale/empty dep array would freeze those closures on the
  // first render's `tensions` snapshot — a real staleness bug, not a
  // micro-optimization worth the risk for a small per-page tension list.
  function actionsFor(t: Tension): AdjudicationAction[] {
    return [
      { key: "a", label: "Acknowledge", onInvoke: () => acknowledge(t.tension_id) },
      { key: "r", label: "Resolve…", onInvoke: () => openResolve(t.tension_id) },
      { key: "i", label: "Mark irreconcilable", onInvoke: () => irreconcilable(t.tension_id) },
      { key: "s", label: "Suppress attribute", onInvoke: () => suppressAttribute(t.tension_id) },
      { key: "x", label: "Dismiss as spurious", onInvoke: () => dismissSpurious(t.tension_id) },
      { key: "p", label: "Promote visibility", onInvoke: () => promoteVisibility(t.tension_id) },
      { key: "d", label: "Demote visibility", onInvoke: () => demoteVisibility(t.tension_id) },
    ];
  }

  const clearFilters = () => {
    setTtype("");
    setStatus("");
    setVisibility("");
    setMinImpact("");
  };

  if (forbidden)
    return (
      <div className={styles.page}>
        <PageHeader
          title="Tensions"
          description="Conflicts between sources. Only people adjudicate them."
        />
        <EmptyState
          tone="error"
          title="Reviewer role required"
          description="Viewing and adjudicating tensions requires the admin role or a can_adjudicate grant."
        />
      </div>
    );

  return (
    <div className={styles.page}>
      <PageHeader
        title="Tensions"
        description="Conflicts between sources. Only people adjudicate them."
      />
      {/* PUS-P5-X4: in scope mine these are the owner's own tensions; he decides them. */}
      <ScopeNote />
      <FilterBar onClear={clearFilters}>
        <Select
          label="Type"
          value={ttype}
          onChange={setTtype}
          options={TTYPES.map((t) => ({ value: t, label: t || "all" }))}
        />
        <Select
          label="Status"
          value={status}
          onChange={setStatus}
          options={STATUSES.map((s) => ({ value: s, label: s || "all" }))}
        />
        <Select
          label="Visibility"
          value={visibility}
          onChange={setVisibility}
          options={VISIBILITIES.map((v) => ({ value: v, label: v || "all" }))}
        />
        <label className={styles.impactField}>
          min impact
          <input
            type="number"
            step="0.1"
            min={0}
            className={styles.impactInput}
            value={minImpact}
            onChange={(e) => setMinImpact(e.target.value)}
          />
        </label>
      </FilterBar>

      {toast && (
        <div className={styles.toastwrap}>
          <Toast tone={toast.tone} message={toast.message} onDismiss={() => setToast(null)} />
        </div>
      )}

      {error && (
        <EmptyState
          tone="error"
          title="Failed to load tensions"
          description={error}
          action={{ label: "Retry", onClick: () => void load() }}
        />
      )}

      {!error && loading && tensions.length === 0 && <Spinner label="Loading tensions" />}

      {!error && (!loading || tensions.length > 0) && (
        <div className={styles.tablewrap}>
          <TensionTable
            tensions={tensions}
            expandedPoles={expandedPoles}
            onToggle={(id) => void toggle(id)}
            renderActions={(t) => (
              <AdjudicationActions
                actions={actionsFor(t)}
                disabled={busyId === t.tension_id || resolveTarget !== null}
              />
            )}
          />
        </div>
      )}

      <Modal
        open={resolveTarget !== null}
        onClose={closeResolve}
        title="Resolve tension"
        footer={
          <>
            <Button variant="ghost" onClick={closeResolve} disabled={resolveBusy}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => void submitResolve()} disabled={resolveBusy}>
              {resolveBusy ? "Resolving…" : "Resolve"}
            </Button>
          </>
        }
      >
        <div className={styles.form}>
          <label className={styles.formField}>
            Rationale
            <textarea value={rationale} onChange={(e) => setRationale(e.target.value)} rows={4} />
          </label>
          <label className={styles.formField}>
            Citation
            <input
              type="text"
              value={citation}
              onChange={(e) => setCitation(e.target.value)}
              placeholder="e.g. GOST 12.2-2021 §4.3"
            />
          </label>
          {resolveError && <p className={styles.error}>{resolveError}</p>}
        </div>
      </Modal>
    </div>
  );
}
