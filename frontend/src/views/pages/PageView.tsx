// Route-parent for `/pages/:id` (Wave 6a Task A3). Fetches the page + its revision
// list (GET /pages/{id}, /pages/{id}/revisions) and — for entity pages only, a
// topic page has no `entity_id` — the entity header and the burn-in-gated
// per-entity tension list (GET /entities/{id}/tensions). Wraps the presentational
// `src/pages/PageView.tsx` (markdown + revisions) with that chrome, plus the
// EntityGraph neighborhood panel (stub from A1a / impl from A4 — same pinned
// props either way). Proves empty/loading/error/403 (Global constraint 14).
import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { ApiError, api, getEntity, getEntityTensions, searchEntities } from "../../api/client";
import { ScopeNote } from "../../components/scope/ScopeSelector";
import { PageView as PageBody, type PageMeta, type PageRevisionMeta } from "../../pages/PageView";
import { Badge } from "../../components/ui/Badge";
import { PageHeader } from "../../components/ui/PageHeader";
import { SourcesDrawer } from "../../components/SourcesDrawer";
import { EmptyState } from "../../components/ui/EmptyState";
import { Spinner } from "../../components/ui/Spinner";
import { StatusLine } from "../../components/ui/StatusLine";
import type { EntityDetail, EntityTension } from "../../api/types";
import { EntitySide } from "./EntitySide";
import { entityPath } from "./entityPath";
import styles from "./PageView.module.css";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export function PageView() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();

  const [page, setPage] = useState<PageMeta | null>(null);
  const [revisions, setRevisions] = useState<PageRevisionMeta[]>([]);
  const [entity, setEntity] = useState<EntityDetail | null>(null);
  const [tensions, setTensions] = useState<EntityTension[]>([]);
  const [loading, setLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [wikiStatus, setWikiStatus] = useState<string | null>(null);
  const [sourceMarker, setSourceMarker] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!id) return;
    setLoading(true);
    setNotFound(false);
    setForbidden(false);
    setError(null);
    try {
      const [pageMeta, revs] = await Promise.all([
        api<PageMeta>(`/pages/${encodeURIComponent(id)}`),
        api<PageRevisionMeta[]>(`/pages/${encodeURIComponent(id)}/revisions`),
      ]);
      setPage(pageMeta);
      setRevisions(revs);
      if (pageMeta.entity_id) {
        const [entityDetail, entityTensions] = await Promise.all([
          getEntity(pageMeta.entity_id),
          getEntityTensions(pageMeta.entity_id),
        ]);
        setEntity(entityDetail);
        setTensions(entityTensions);
      } else {
        setEntity(null);
        setTensions([]);
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) setNotFound(true);
      else if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(`Page fetch failed: ${describeError(e)}`);
    } finally {
      setLoading(false);
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  const onDiff = useCallback(
    (fromRev: number, toRev: number) => {
      if (!id) return;
      navigate(`/pages/${encodeURIComponent(id)}/diff?from=${fromRev}&to=${toRev}`);
    },
    [id, navigate],
  );

  // A link that carries the thing's id opens that thing (a merged one: the one that holds its content now), else says
  // plainly that it is gone. A link that is only a name (a page written before the ids, or the model's own words) opens
  // the ONE entity of exactly that name; a name of several, or of none, opens the search for it: a guess would show
  // another thing under that name.
  const onWikiLink = useCallback(
    async (name: string, linkedId?: string) => {
      setWikiStatus(`Looking up “${name}”…`);
      try {
        let entityId = linkedId;
        if (!entityId) {
          const hits = await searchEntities({ q: name, limit: 100 });
          const exact = hits.filter((h) => h.canonical_name === name);
          if (exact.length !== 1) {
            navigate(`/browse?q=${encodeURIComponent(name)}`);
            return;
          }
          entityId = exact[0].entity_id;
        }
        let detail = await getEntity(entityId);
        if (detail.survivor_id) detail = await getEntity(detail.survivor_id);
        if (detail.status === "merged") {
          setWikiStatus(`“${name}” is no longer in the knowledge base.`);
          return;
        }
        setWikiStatus(null);
        navigate(entityPath(detail));
      } catch (e) {
        setWikiStatus(
          linkedId && e instanceof ApiError && e.status === 404
            ? `“${name}” is no longer in the knowledge base.`
            : `Lookup failed: ${describeError(e)}`,
        );
      }
    },
    [navigate],
  );

  const onGraphNavigate = useCallback(
    (entityId: string) => {
      void (async () => {
        try {
          navigate(entityPath(await getEntity(entityId)));
        } catch (e) {
          setWikiStatus(`Navigation failed: ${describeError(e)}`);
        }
      })();
    },
    [navigate],
  );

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
        <Spinner label="Loading page" />
      </div>
    );
  }

  if (notFound) {
    return (
      <div className={styles.wrap}>
        <EmptyState
          title="Page not found"
          description={`No page exists for id ${id}.`}
          action={{ label: "Back to Browse", onClick: () => navigate("/browse") }}
        />
      </div>
    );
  }

  if (error || !page) {
    return (
      <div className={styles.wrap}>
        <EmptyState
          title="Could not load this page"
          description={error ?? "Unknown error"}
          tone="error"
          action={{ label: "Retry", onClick: () => void load() }}
        />
      </div>
    );
  }

  const currentRevision = revisions.find((r) => r.rev === page.current_rev);
  const metaLine = [
    page.kind,
    `rev ${page.current_rev}`,
    page.generator_version,
    currentRevision?.created_at,
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <div className={styles.wrap}>
      <PageHeader title={<span dir="auto">{page.title}</span>} description={metaLine}>
        {entity && (
          <div className={styles.entityTop}>
            <Badge tone="accent">{entity.entity_class}</Badge>
            <Badge>{entity.entity_type}</Badge>
            <Badge tone={entity.status === "active" ? "ok" : "neutral"}>{entity.status}</Badge>
            <span className={styles.claimCount}>{entity.claim_count} contributing claims</span>
          </div>
        )}
      </PageHeader>
      {entity?.description && <p className={styles.description}>{entity.description}</p>}

      <ScopeNote />
      {wikiStatus && <StatusLine tone="info">{wikiStatus}</StatusLine>}

      <div className={styles.layout}>
        <div className={styles.main}>
          {entity && page.markdown === null && (
            <p>
              <Link to={entityPath({ entity_id: entity.entity_id, page_id: null })}>
                See what the documents say about it
              </Link>
            </p>
          )}
          <PageBody
            page={page}
            revisions={revisions}
            onDiff={onDiff}
            onWikiLink={(name, entityId) => void onWikiLink(name, entityId)}
            onSourceClick={setSourceMarker}
          />
        </div>

        <EntitySide
          entityId={entity?.entity_id ?? null}
          tensions={tensions}
          onNavigate={onGraphNavigate}
          onSplit={() => void load()}
        />
      </div>

      <SourcesDrawer pageId={id} marker={sourceMarker} onClose={() => setSourceMarker(null)} />
    </div>
  );
}
