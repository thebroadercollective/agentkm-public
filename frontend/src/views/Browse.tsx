// Browse landing (Wave 6a Task A3): entity search + list over `GET /entities?q=`.
// Clicking a result resolves the entity's page (EntitySearchHit carries no page_id —
// `GET /entities/{id}` does) and navigates to `/pages/:id`; an entity without a page
// opens its plain view, `/entities/:id` (s147-noview). Proves empty/loading/error/403
// (Global constraint 14).
import { useCallback, useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { ApiError, getEntity, searchEntities } from "../api/client";
import type { EntitySearchHit } from "../api/types";
import { EmptyState } from "../components/ui/EmptyState";
import { FilterBar } from "../components/ui/FilterBar";
import { PageHeader } from "../components/ui/PageHeader";
import { Select } from "../components/ui/Select";
import { Spinner } from "../components/ui/Spinner";
import { StatusLine } from "../components/ui/StatusLine";
import { Table } from "../components/ui/Table";
import { entityPath } from "./pages/entityPath";
import styles from "./Browse.module.css";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

const ENTITY_CLASS_OPTIONS = [
  { value: "", label: "All classes" },
  { value: "reference", label: "Reference" },
  { value: "instance", label: "Instance" },
];

const SEARCH_DEBOUNCE_MS = 250;

export function Browse() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [q, setQ] = useState(params.get("q") ?? ""); // a [[name]] link that names no one entity opens here
  const [entityClass, setEntityClass] = useState("");
  const [results, setResults] = useState<EntitySearchHit[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [navStatus, setNavStatus] = useState<string | null>(null);

  const load = useCallback(async (query: string, cls: string) => {
    setLoading(true);
    setForbidden(false);
    setError(null);
    try {
      const hits = await searchEntities({
        q: query || undefined,
        entity_class: cls || undefined,
        limit: 50,
      });
      setResults(hits);
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(`Search failed: ${describeError(e)}`);
    } finally {
      setLoading(false);
    }
  }, []);

  // Debounced: re-search SEARCH_DEBOUNCE_MS after the user stops typing/changing
  // the filter, rather than firing a request per keystroke.
  useEffect(() => {
    const t = setTimeout(() => void load(q, entityClass), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [q, entityClass, load]);

  const openEntity = useCallback(
    async (hit: EntitySearchHit) => {
      setNavStatus(null);
      try {
        const detail = await getEntity(hit.entity_id);
        navigate(entityPath(detail));
      } catch (e) {
        setNavStatus(`Could not open “${hit.canonical_name}”: ${describeError(e)}`);
      }
    },
    [navigate],
  );

  if (forbidden) {
    return (
      <div className={styles.page}>
        <EmptyState title="Access denied" description="Sign in to browse entities." tone="error" />
      </div>
    );
  }

  return (
    <div className={styles.page}>
      <PageHeader
        title="Browse"
        description="Entity and topic pages synthesised from the corpus."
      />

      <FilterBar
        onClear={
          q || entityClass
            ? () => {
                setQ("");
                setEntityClass("");
              }
            : undefined
        }
      >
        <label className={styles.searchField}>
          search
          <input
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="entity name…"
            aria-label="Search"
          />
        </label>
        <Select
          label="Class"
          value={entityClass}
          options={ENTITY_CLASS_OPTIONS}
          onChange={setEntityClass}
        />
      </FilterBar>

      {navStatus && <StatusLine tone="warn">{navStatus}</StatusLine>}
      {error && (
        <EmptyState
          title="Could not load entities"
          description={error}
          tone="error"
          action={{ label: "Retry", onClick: () => void load(q, entityClass) }}
        />
      )}

      {!error && loading && <Spinner label="Searching entities" />}

      {!error && !loading && results && results.length === 0 && (
        <EmptyState
          title="No entities found"
          description={q ? `No entities match “${q}”.` : "No entities in the corpus yet."}
        />
      )}

      {!error && !loading && results && results.length > 0 && (
        <Table
          caption="Entities"
          rowKey={(r: EntitySearchHit) => r.entity_id}
          rows={results}
          onRowClick={(r) => void openEntity(r)}
          columns={[
            {
              key: "canonical_name",
              header: "Name",
              render: (r) => <span dir="auto">{r.canonical_name}</span>,
            },
            { key: "entity_class", header: "Class", render: (r) => r.entity_class },
            { key: "entity_type", header: "Type", render: (r) => r.entity_type },
            {
              key: "claim_count",
              header: "Claims",
              align: "right",
              render: (r) => r.claim_count,
            },
          ]}
        />
      )}
    </div>
  );
}
