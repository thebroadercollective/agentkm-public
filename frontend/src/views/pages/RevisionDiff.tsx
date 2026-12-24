// Route-parent for `/pages/:id/diff?from=&to=` (Wave 6a Task A3). Fetches the page
// (for the back-link + title) and the revisions list (for the from/to picker), then
// GET /pages/{id}/diff?from=&to= once both are chosen. Wraps the presentational
// `src/pages/RevisionDiff.tsx`. Proves empty/loading/error/403 (Global constraint 14):
// missing/invalid `from`/`to` degrades to an in-page picker rather than a raw 422.
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { ApiError, api } from "../../api/client";
import type { PageMeta, PageRevisionMeta } from "../../pages/PageView";
import { RevisionDiff as RevisionDiffBody, type DiffView } from "../../pages/RevisionDiff";
import { EmptyState } from "../../components/ui/EmptyState";
import { PageHeader } from "../../components/ui/PageHeader";
import { Select } from "../../components/ui/Select";
import { Spinner } from "../../components/ui/Spinner";
import styles from "./RevisionDiff.module.css";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function parseRev(raw: string | null): number | null {
  if (!raw) return null;
  const n = Number(raw);
  return Number.isInteger(n) && n > 0 ? n : null;
}

export function RevisionDiff() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const fromRev = parseRev(searchParams.get("from"));
  const toRev = parseRev(searchParams.get("to"));

  const [page, setPage] = useState<PageMeta | null>(null);
  const [revisions, setRevisions] = useState<PageRevisionMeta[]>([]);
  const [diff, setDiff] = useState<DiffView | null>(null);
  const [loading, setLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);
  // Distinct from `notFound`: a diff-fetch 404 means "this from/to pair doesn't resolve"
  // (e.g. a stale/unknown revision), not "the page doesn't exist" — it must keep the
  // from/to picker mounted so the user can recover, rather than promoting to the
  // full-screen not-found state below.
  const [diffNotFound, setDiffNotFound] = useState(false);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Page + revision list load once per page id (drives the picker and the back-link).
  const loadPage = useCallback(async () => {
    if (!id) return;
    try {
      const [pageMeta, revs] = await Promise.all([
        api<PageMeta>(`/pages/${encodeURIComponent(id)}`),
        api<PageRevisionMeta[]>(`/pages/${encodeURIComponent(id)}/revisions`),
      ]);
      setPage(pageMeta);
      setRevisions(revs);
      return true;
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) setNotFound(true);
      else if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(`Page fetch failed: ${describeError(e)}`);
      return false;
    }
  }, [id]);

  // Diff loads whenever both from/to are present and valid.
  const loadDiff = useCallback(async () => {
    if (!id || fromRev === null || toRev === null) {
      setDiff(null);
      return;
    }
    setDiffNotFound(false);
    try {
      const d = await api<DiffView>(
        `/pages/${encodeURIComponent(id)}/diff?from=${fromRev}&to=${toRev}`,
      );
      setDiff(d);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        setDiff(null);
        setDiffNotFound(true);
      } else if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(`Diff fetch failed: ${describeError(e)}`);
    }
  }, [id, fromRev, toRev]);

  useEffect(() => {
    setLoading(true);
    setNotFound(false);
    setDiffNotFound(false);
    setForbidden(false);
    setError(null);
    void (async () => {
      const ok = await loadPage();
      if (ok) await loadDiff();
      setLoading(false);
    })();
    // loadDiff intentionally re-runs below on from/to changes alone (no repeat page fetch).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  useEffect(() => {
    if (page === null) return; // initial load effect above already covers first render
    setError(null);
    void loadDiff();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fromRev, toRev]);

  const revOptions = useMemo(
    () =>
      // Defensive: a malformed 200 (non-array revisions payload) must not throw —
      // fall back to no options, which degrades to the existing empty picker state.
      (Array.isArray(revisions) ? revisions : []).map((r) => ({
        value: String(r.rev),
        label: `rev ${r.rev}${r.is_current ? " (current)" : ""}`,
      })),
    [revisions],
  );

  function pick(which: "from" | "to", value: string) {
    const next = new URLSearchParams(searchParams);
    if (value) next.set(which, value);
    else next.delete(which);
    setSearchParams(next, { replace: true });
  }

  if (!id) return <EmptyState title="No page id" />;

  if (forbidden) {
    return (
      <div className={styles.wrap}>
        <EmptyState title="Access denied" description="Sign in to browse pages." tone="error" />
      </div>
    );
  }

  if (loading) {
    return (
      <div className={styles.wrap}>
        <Spinner label="Loading diff" />
      </div>
    );
  }

  if (notFound) {
    return (
      <div className={styles.wrap}>
        <EmptyState
          title="Page or revision not found"
          description={`No matching page/revision for id ${id}.`}
          action={{ label: "Back to Browse", onClick: () => navigate("/browse") }}
        />
      </div>
    );
  }

  if (error) {
    return (
      <div className={styles.wrap}>
        <EmptyState
          title="Could not load the diff"
          description={error}
          tone="error"
          action={{ label: "Retry", onClick: () => void loadDiff() }}
        />
      </div>
    );
  }

  return (
    <div className={styles.wrap}>
      <PageHeader
        title="Revision diff"
        description={
          <Link className={styles.backLink} to={`/pages/${encodeURIComponent(id)}`}>
            ← {page?.title ?? "back to page"}
          </Link>
        }
      />

      <div className={styles.picker}>
        <Select
          label="From"
          value={fromRev !== null ? String(fromRev) : ""}
          options={[{ value: "", label: "select…" }, ...revOptions]}
          onChange={(v) => pick("from", v)}
        />
        <Select
          label="To"
          value={toRev !== null ? String(toRev) : ""}
          options={[{ value: "", label: "select…" }, ...revOptions]}
          onChange={(v) => pick("to", v)}
        />
      </div>

      {fromRev === null || toRev === null ? (
        <EmptyState
          title="Pick two revisions to compare"
          description="Choose a from and to revision above."
        />
      ) : diffNotFound ? (
        <EmptyState
          title="Revision not found"
          description={`No diff for rev ${fromRev} → ${toRev}. Pick different revisions above.`}
          tone="error"
        />
      ) : diff ? (
        <RevisionDiffBody diff={diff} />
      ) : (
        <Spinner label="Loading diff" />
      )}
    </div>
  );
}
