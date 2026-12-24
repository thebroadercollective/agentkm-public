import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { api, ApiError } from "../api/client";
import type { RunSummary, SuiteId } from "../api/types";
import { ACTIVE_STATUSES, SUITE_ORDER } from "../api/types";
import { Meter, Section, StatusBadge } from "../components/bits";
import { Button, EmptyState, Icon, IconButton, Modal, PageHeader, Segmented, Spinner, StatusLine } from "../components/ui";
import { fmtDate, fmtElapsed, fmtInt, fmtValue, STAGE_LABEL } from "../lib/format";
import { useLoad, usePoll } from "../lib/hooks";
import { metricDef, useRegistry } from "../lib/registry";
import { SaveRunModal } from "./SaveRunModal";

function ActiveRunCard({ run }: { run: RunSummary }) {
  const reg = useRegistry();
  const { data } = usePoll(() => api.progress(run.id), 2000, (p) => ACTIVE_STATUSES.includes(p.status), [run.id]);
  return (
    <Link to={`/runs/${run.id}/live`} className="active-card">
      <div className="active-card-head">
        <div>
          <p className="run-title">{run.model_name}</p>
          <p className="run-meta">
            {run.quantization}
            {data?.queued_behind
              ? `, waiting for run ${data.queued_behind.id.slice(0, 8)} (same model and endpoint)`
              : data && data.status !== "queued"
                ? `, running for ${fmtElapsed(data.elapsed_s)}`
                : ""}
          </p>
        </div>
        <StatusBadge status={data?.status ?? run.status} />
      </div>
      <div className="active-card-body">
        {SUITE_ORDER.filter((s) => run.suites.includes(s)).map((s) => {
          const p = data?.suites[s];
          return (
            <Meter
              key={s}
              label={reg.suites[s].endpoint}
              value={p?.done ?? 0}
              max={p?.total ?? 1}
              detail={p ? `${STAGE_LABEL[p.stage]}, ${fmtInt(p.done)} of ${fmtInt(p.total)} ${reg.suites[s].unit}s` : "Waiting"}
            />
          );
        })}
      </div>
    </Link>
  );
}

function HeadlineChips({ run }: { run: RunSummary }) {
  const reg = useRegistry();
  if (!run.headline) return <span className="muted">No scores yet</span>;
  return (
    <span className="chips">
      {SUITE_ORDER.filter((s) => run.headline?.[s]).map((s: SuiteId) => {
        const h = run.headline![s]!;
        const def = reg.suites[s];
        const m = metricDef(reg, s, def.headline);
        return (
          <span key={s} className={`chip${h.disqualified ? " chip-bad" : ""}`} title={`${def.endpoint}: ${m?.label}`}>
            <span className="chip-k">{def.endpoint.replace("km-", "")}</span>
            <span className="chip-v num">{m ? fmtValue(m.fmt, h.value) : h.value}</span>
            {h.disqualified && (
              <span className="chip-flag">
                <Icon name="error" size={12} /> disqualified
              </span>
            )}
          </span>
        );
      })}
    </span>
  );
}

interface RowProps {
  run: RunSummary;
  selected: boolean;
  selectable: boolean;
  onToggle: () => void;
  onSave: () => void;
  onDelete: () => void;
}

function RunRow({ run, selected, selectable, onToggle, onSave, onDelete }: RowProps) {
  const title = run.saved && run.name ? run.name : run.model_name;
  const href = ACTIVE_STATUSES.includes(run.status) || run.status === "failed" || run.status === "cancelled" ? `/runs/${run.id}/live` : `/runs/${run.id}`;
  const canCompare = run.status === "complete";
  return (
    <li className={`run-row${selected ? " selected" : ""}`}>
      <label className="run-check" title={canCompare ? "Select for comparison" : "Only finished runs can be compared"}>
        <input
          type="checkbox"
          checked={selected}
          disabled={!canCompare || (!selected && !selectable)}
          onChange={onToggle}
          aria-label={`Select ${title} for comparison`}
        />
      </label>
      <div className="run-main">
        <Link to={href} className="run-title-link">
          {title}
        </Link>
        <p className="run-meta">
          {run.saved && run.name ? `${run.model_name}, ${run.quantization}` : run.quantization}
          <span className="sep" aria-hidden="true" />
          {fmtDate(run.created_at)}
          <span className="sep" aria-hidden="true" />
          <span className="mono">{run.id}</span>
        </p>
        {run.saved && run.description && <p className="run-desc">{run.description}</p>}
      </div>
      <div className="run-scores">
        <HeadlineChips run={run} />
      </div>
      <div className="run-status">
        <StatusBadge status={run.status} />
      </div>
      <div className="run-actions">
        <IconButton icon="saved" label={run.saved ? "Edit name and description" : "Save run"} size="sm" onClick={onSave} />
        <IconButton icon="trash" label="Delete run" size="sm" onClick={onDelete} />
      </div>
    </li>
  );
}

export function RunsPage() {
  const navigate = useNavigate();
  const [q, setQ] = useState("");
  const [term, setTerm] = useState("");
  const [list, setList] = useState<"recent" | "saved">("recent");
  const [sp] = useSearchParams();
  // "Compare" on a results page lands here with that run pre-selected as the reference.
  const [selected, setSelected] = useState<string[]>(() => (sp.get("compare") ? [sp.get("compare")!] : []));
  const [saving, setSaving] = useState<RunSummary | null>(null);
  const [deleting, setDeleting] = useState<RunSummary | null>(null);
  const [delError, setDelError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    const t = setTimeout(() => setTerm(q.trim()), 250);
    return () => clearTimeout(t);
  }, [q]);

  const all = useLoad(() => api.runs({ q: term || undefined }), [term]);
  const runs = all.data ?? [];
  const active = runs.filter((r) => ACTIVE_STATUSES.includes(r.status));
  const saved = runs.filter((r) => r.saved);
  const recent = runs.filter((r) => !ACTIVE_STATUSES.includes(r.status));
  const shown = list === "saved" ? saved : recent;

  const toggle = (id: string) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : s.length >= 3 ? s : [...s, id]));

  const confirmDelete = async () => {
    if (!deleting) return;
    try {
      await api.remove(deleting.id);
      setSelected((s) => s.filter((x) => x !== deleting.id));
      setNotice(`Deleted ${deleting.name ?? deleting.model_name}.`);
      setDeleting(null);
      all.reload();
    } catch (e) {
      setDelError(e instanceof ApiError ? e.detail : String(e));
    }
  };

  return (
    <div className="page">
      <PageHeader
        title="Runs"
        description="Every evaluation of a candidate model. Select two or three finished runs to compare them."
        actions={
          <Button variant="primary" onClick={() => navigate("/new")}>
            <Icon name="plus" size={16} /> New evaluation
          </Button>
        }
      />

      {notice && <StatusLine tone="ok">{notice}</StatusLine>}

      {active.length > 0 && (
        <Section title="In progress" id="active-runs">
          <div className="active-grid">
            {active.map((r) => (
              <ActiveRunCard key={r.id} run={r} />
            ))}
          </div>
        </Section>
      )}

      <Section
        title={list === "saved" ? "Saved runs" : "Recent runs"}
        id="run-list"
        actions={
          <div className="list-tools">
            <div className="search">
              <Icon name="search" size={16} />
              <input
                type="search"
                placeholder="Search name, model or quantisation"
                aria-label="Search runs by name, model or quantisation"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
            </div>
            <Segmented
              aria-label="Which runs to list"
              size="sm"
              value={list}
              onChange={setList}
              options={[
                { value: "recent", label: `Recent (${recent.length})` },
                { value: "saved", label: `Saved (${saved.length})` },
              ]}
            />
          </div>
        }
      >
        {all.loading && !all.data ? (
          <div className="loading">
            <Spinner /> Loading runs
          </div>
        ) : all.error ? (
          <EmptyState tone="error" title="Runs could not be loaded" description={all.error} action={{ label: "Try again", onClick: all.reload }} />
        ) : shown.length === 0 ? (
          <EmptyState
            title={term ? `No runs match "${term}"` : list === "saved" ? "No saved runs yet" : "No runs yet"}
            description={
              term
                ? "Try a model name such as Qwen, or a quantisation such as FP8."
                : list === "saved"
                  ? "Save a finished run to keep it here with a name and a description."
                  : "Start an evaluation to see it here."
            }
            action={term ? { label: "Clear search", onClick: () => setQ("") } : { label: "New evaluation", onClick: () => navigate("/new") }}
          />
        ) : (
          <ul className="run-list" aria-label={list === "saved" ? "Saved runs" : "Recent runs"}>
            {shown.map((r) => (
              <RunRow
                key={r.id}
                run={r}
                selected={selected.includes(r.id)}
                selectable={selected.length < 3}
                onToggle={() => toggle(r.id)}
                onSave={() => setSaving(r)}
                onDelete={() => {
                  setDelError(null);
                  setDeleting(r);
                }}
              />
            ))}
          </ul>
        )}
      </Section>

      {selected.length > 0 && (
        <div className="compare-bar" role="region" aria-label="Comparison selection">
          <span>
            {selected.length === 1
              ? "1 run selected. Pick one or two more to compare."
              : `${selected.length} runs selected. The first one you picked is the reference.`}
          </span>
          <span className="compare-bar-actions">
            <Button variant="ghost" size="sm" onClick={() => setSelected([])}>
              Clear
            </Button>
            <Button
              variant="primary"
              size="sm"
              disabled={selected.length < 2}
              onClick={() => navigate(`/compare?runs=${selected.join(",")}&ref=${selected[0]}`)}
            >
              <Icon name="compare" size={16} /> Compare {selected.length > 1 ? selected.length : ""} runs
            </Button>
          </span>
        </div>
      )}

      <SaveRunModal
        run={saving}
        onClose={() => setSaving(null)}
        onSaved={() => {
          setNotice(`Saved ${saving?.model_name ?? "run"}.`);
          setSaving(null);
          all.reload();
        }}
      />

      <Modal
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        title="Delete this run?"
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeleting(null)}>
              Keep it
            </Button>
            <Button variant="danger" onClick={() => void confirmDelete()}>
              Delete run
            </Button>
          </>
        }
      >
        <p>
          <strong>{deleting?.name ?? deleting?.model_name}</strong> ({deleting?.quantization}) and all its calls, scores and
          issues will be removed. This cannot be undone.
        </p>
        {deleting?.headline && (
          <p className="muted">Comparisons that used this run will no longer open.</p>
        )}
        {delError && <StatusLine tone="error">{delError}</StatusLine>}
      </Modal>
    </div>
  );
}
