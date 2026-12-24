import { useMemo, useState } from "react";

import { api } from "../api/client";
import type { Fmt, ItemDetail, ItemRow, SuiteId } from "../api/types";
import { LangTag } from "../components/bits";
import { Drawer, EmptyState, FilterBar, Select, Spinner, Table } from "../components/ui";
import type { TableColumn } from "../components/ui";
import { fmtValue } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { issueDef, metricDef, useRegistry } from "../lib/registry";

function Json({ value }: { value: unknown }) {
  return <pre className="json">{typeof value === "string" ? value : JSON.stringify(value, null, 2)}</pre>;
}

function KV({ value }: { value: Record<string, unknown> }) {
  const entries = Object.entries(value ?? {});
  if (!entries.length) return <p className="muted">Nothing recorded.</p>;
  return (
    <dl className="kv">
      {entries.map(([k, v]) => (
        <div key={k}>
          <dt>{k.replace(/_/g, " ")}</dt>
          <dd>{typeof v === "object" && v !== null ? Array.isArray(v) ? (v as unknown[]).map(String).join("; ") : <Json value={v} /> : String(v)}</dd>
        </div>
      ))}
    </dl>
  );
}

export function ItemDrawer({
  runId,
  suite,
  unit,
  onClose,
  scoring = "current",
  fmt,
}: {
  runId: string;
  suite: SuiteId;
  unit: string | null;
  onClose: () => void;
  /** The scoring the page shows (UI review m7): the drawer reads the same one. */
  scoring?: string;
  /** The headline format; the item score is printed with it (UI review m4). */
  fmt?: Fmt;
}) {
  const d = useLoad<ItemDetail | null>(() => (unit ? api.item(runId, suite, unit, scoring) : Promise.resolve(null)), [runId, suite, unit, scoring]);
  return (
    <Drawer open={unit !== null} onClose={onClose} title={unit ?? ""} subtitle={d.data ? `Score ${fmt ? fmtValue(fmt, d.data.score) : d.data.score ?? "–"}` : undefined} width={760}>
      {d.loading ? (
        <div className="loading">
          <Spinner /> Loading item
        </div>
      ) : d.error ? (
        <EmptyState tone="error" title="This item could not be loaded" description={d.error} />
      ) : d.data ? (
        <div className="item-detail">
          <section>
            <h3 className="sub-title">Input</h3>
            <KV value={d.data.input} />
          </section>
          <section>
            <h3 className="sub-title">Calls ({d.data.calls.length})</h3>
            {d.data.calls.map((c) => (
              <details key={`${c.step}-${c.seq}`} className="call">
                <summary>
                  <span className="mono">
                    {c.seq}. {c.step}
                  </span>
                  <span className="muted">finish: {c.finish_reason ?? "–"}</span>
                </summary>
                <div className="call-body">
                  <div>
                    <p className="call-part">Request</p>
                    <Json value={c.request} />
                  </div>
                  <div>
                    <p className="call-part">Response</p>
                    <Json value={c.response} />
                  </div>
                  <div>
                    <p className="call-part">Usage</p>
                    <Json value={c.usage} />
                  </div>
                </div>
              </details>
            ))}
          </section>
          <section className="side-by-side">
            <div>
              <h3 className="sub-title">Delivered output</h3>
              <KV value={d.data.delivered} />
            </div>
            <div>
              <h3 className="sub-title">Judge labels</h3>
              <KV value={d.data.judge} />
            </div>
          </section>
          <section>
            <h3 className="sub-title">Item metrics</h3>
            <KV value={d.data.metrics} />
          </section>
        </div>
      ) : null}
    </Drawer>
  );
}

/** Expected page size of GET /items (the contract does not pin it; a short page means the last page). */
export const ITEMS_PAGE_SIZE = 25;

export interface ItemFilters {
  language: string;
  topic: string;
  family: string;
  issue: string;
}

export function ItemExplorer({
  runId,
  suite,
  scoring = "current",
  filters,
  setFilters,
  onOpen,
}: {
  runId: string;
  suite: SuiteId;
  /** The scoring the page shows (UI review m7). */
  scoring?: string;
  filters: ItemFilters;
  setFilters: (f: ItemFilters) => void;
  onOpen: (unit: string) => void;
}) {
  const reg = useRegistry();
  const [page, setPage] = useState(1);
  const rows = useLoad(() => api.items(runId, { suite, ...filters, page, scoring }), [runId, suite, filters.language, filters.topic, filters.family, filters.issue, page, scoring]);
  // Topic/family options from an unfiltered page (keeps every option visible while filtering).
  const all = useLoad(() => api.items(runId, { suite, page_size: 200, scoring }), [runId, suite, scoring]);
  const opts = useMemo(() => {
    const src = all.data?.items ?? [];
    const uniq = (xs: (string | null)[]) => [...new Set(xs.filter((x): x is string => !!x))].sort();
    return { topics: uniq(src.map((r) => r.topic)), families: uniq(src.map((r) => r.family)) };
  }, [all.data]);
  const def = reg.suites[suite];
  const headFmt = metricDef(reg, suite, def.headline)?.fmt;

  const columns: TableColumn<ItemRow>[] = [
    { key: "unit_id", header: def.unit === "pair" ? "Batch" : def.unit[0].toUpperCase() + def.unit.slice(1), render: (r) => <span className="mono">{r.unit_id}</span> },
    { key: "language", header: "Language", render: (r) => <LangTag lang={r.language} /> },
    ...(opts.topics.length ? [{ key: "topic", header: "Topic", render: (r: ItemRow) => r.topic ?? "–" }] : []),
    ...(opts.families.length ? [{ key: "family", header: "Family", render: (r: ItemRow) => r.family ?? "–" }] : []),
    { key: "score", header: "Score", align: "right", render: (r) => <span className="num">{headFmt ? fmtValue(headFmt, r.score) : r.score ?? "–"}</span> },
    {
      key: "issues",
      header: "Issues",
      render: (r) =>
        r.issues.length ? (
          <span className="chips">
            {r.issues.map((i) => (
              <span key={i} className={`mini-issue sev-${issueDef(reg, suite, i)?.severity ?? "minor"}`} title={issueDef(reg, suite, i)?.label}>
                {i}
              </span>
            ))}
          </span>
        ) : (
          <span className="muted">–</span>
        ),
    },
  ];

  const set = (k: keyof ItemFilters) => (v: string) => {
    setPage(1);
    setFilters({ ...filters, [k]: v });
  };
  const anyFilter = Object.values(filters).some(Boolean);

  return (
    <div className="explorer">
      <FilterBar onClear={anyFilter ? () => setFilters({ language: "", topic: "", family: "", issue: "" }) : undefined}>
        <Select label="Language" value={filters.language} onChange={set("language")} options={[{ value: "", label: "All" }, { value: "en", label: "English" }, { value: "ru", label: "Russian" }, { value: "zh", label: "Chinese" }]} />
        {opts.topics.length > 0 && <Select label="Topic" value={filters.topic} onChange={set("topic")} options={[{ value: "", label: "All" }, ...opts.topics.map((t) => ({ value: t, label: t }))]} />}
        {opts.families.length > 0 && <Select label="Family" value={filters.family} onChange={set("family")} options={[{ value: "", label: "All" }, ...opts.families.map((t) => ({ value: t, label: t }))]} />}
        <Select label="Issue" value={filters.issue} onChange={set("issue")} options={[{ value: "", label: "Any" }, ...def.issues.map((i) => ({ value: i.id, label: i.label }))]} />
      </FilterBar>
      {rows.loading && !rows.data ? (
        <div className="loading">
          <Spinner /> Loading items
        </div>
      ) : rows.error ? (
        <EmptyState tone="error" title="Items could not be loaded" description={rows.error} action={{ label: "Try again", onClick: rows.reload }} />
      ) : (
        <>
          <Table columns={columns} rows={rows.data?.items ?? []} rowKey={(r) => r.unit_id} caption="Items" onRowClick={(r) => onOpen(r.unit_id)} emptyMessage="No items match these filters." />
          <div className="pager">
            <button type="button" className="link-btn" disabled={page === 1} onClick={() => setPage((p) => p - 1)}>
              Previous page
            </button>
            <span className="muted">Page {page}</span>
            <button type="button" className="link-btn" disabled={!rows.data || rows.data.page * rows.data.page_size >= rows.data.total} onClick={() => setPage((p) => p + 1)}>
              Next page
            </button>
          </div>
        </>
      )}
    </div>
  );
}
