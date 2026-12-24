// Route-parent for `/entities/:id` (s147-noview): an entity WITHOUT a page. No page text and no model: the plain list
// GET /entities/{id}/view reads from the store when asked. Every fact, relation and spelling opens the exact passage it
// stands in (INV.01), and an unconfirmed fact or source is never shown without its "advisory" mark. An entity that has a
// published page goes there, so a link to an entity can always point here.
import { useCallback, useContext, useEffect, useState } from "react";
import type { ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { ApiError, getEntity, getEntityTensions, getEntityView } from "../../api/client";
import type {
  EntityTension,
  EntityView as EntityViewData,
  ViewPassage,
  ViewSource,
} from "../../api/types";
import { DocName } from "../../components/DocName";
import { PassageModal, type PassageTarget } from "../../components/PassageModal";
import { LanguageDirections, dirFor } from "../../components/bidi";
import { ScopeNote } from "../../components/scope/ScopeSelector";
import { Badge } from "../../components/ui/Badge";
import { Button } from "../../components/ui/Button";
import { EmptyState } from "../../components/ui/EmptyState";
import { PageHeader } from "../../components/ui/PageHeader";
import { Spinner } from "../../components/ui/Spinner";
import { StatusLine } from "../../components/ui/StatusLine";
import { EntitySide } from "./EntitySide";
import { entityPath } from "./entityPath";
import styles from "./EntityView.module.css";
import pageStyles from "./PageView.module.css";

type State =
  | { kind: "loading" }
  | { kind: "ok"; view: EntityViewData; tensions: EntityTension[] }
  | { kind: "error"; title: string; description: string };

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function failure(e: unknown): State {
  const status = e instanceof ApiError ? e.status : 0;
  if (status === 404) {
    return {
      kind: "error",
      title: "Entity not found",
      description: "No entity exists for this id.",
    };
  }
  if (status === 410) {
    return {
      kind: "error",
      title: "This entry was merged into another entity",
      description: "Search for its name in Browse.",
    };
  }
  if (status === 403) {
    return { kind: "error", title: "Access denied", description: "Sign in to browse entities." };
  }
  return { kind: "error", title: "Could not load this entity", description: describeError(e) };
}

/** Sources shown at once; the rest open on request. */
const SOURCES_SHOWN = 3;

function Advisory() {
  return (
    <span title="Not confirmed: check it against its passage.">
      <Badge tone="warn">advisory</Badge>
    </span>
  );
}

type Shown = ViewSource & { language?: string; advisory?: boolean };

function Sources({ sources, open }: { sources: Shown[]; open: (p: ViewPassage) => void }) {
  const dirs = useContext(LanguageDirections);
  const row = (s: Shown, i: number) => (
    <li key={`${s.chunk_id}-${s.span_start}-${i}`} className={styles.source}>
      <blockquote className={styles.quote} lang={s.language} dir={dirFor(s.language, dirs)}>
        {s.quote}
      </blockquote>
      <div className={styles.where}>
        <span className={styles.doc}>
          <DocName name={s.doc_title} title={s.display_title} inline />
        </span>
        {s.advisory && <Advisory />}
        <Button size="sm" onClick={() => open(s)}>
          Open passage
        </Button>
      </div>
    </li>
  );
  const more = sources.slice(SOURCES_SHOWN);
  return (
    <>
      <ul className={styles.sources}>{sources.slice(0, SOURCES_SHOWN).map(row)}</ul>
      {more.length > 0 && (
        <details>
          <summary>
            {more.length} more passage{more.length === 1 ? "" : "s"}
          </summary>
          <ul className={styles.sources}>{more.map(row)}</ul>
        </details>
      )}
    </>
  );
}

function Section({
  title,
  empty,
  cut,
  children,
}: {
  title: string;
  /** What to say when there is nothing; null = there is something. */
  empty: string | null;
  cut: boolean;
  children: ReactNode;
}) {
  return (
    <section aria-label={title}>
      <h2 className={styles.heading}>{title}</h2>
      {empty !== null ? <p className={styles.note}>{empty}</p> : children}
      {cut && <p className={styles.note}>More exist than are listed.</p>}
    </section>
  );
}

function Rows({
  caption,
  head,
  children,
}: {
  caption: string;
  head: string[];
  children: ReactNode;
}) {
  return (
    <div className={styles.tableWrap}>
      <table className={styles.table} aria-label={caption}>
        <thead>
          <tr>
            {head.map((h) => (
              <th key={h} scope="col">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

export function EntityView() {
  const { id = "" } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const [state, setState] = useState<State>({ kind: "loading" });
  const [reload, setReload] = useState(0);
  const [status, setStatus] = useState<string | null>(null);
  const [passage, setPassage] = useState<PassageTarget | null>(null);

  useEffect(() => {
    let cancelled = false;
    setState({ kind: "loading" });
    setStatus(null);
    setPassage(null);
    getEntityView(id)
      .then(async (view) => {
        if (cancelled) return;
        if (view.page_id) {
          navigate(entityPath(view), { replace: true });
          return;
        }
        const tensions = await getEntityTensions(id);
        if (!cancelled) setState({ kind: "ok", view, tensions });
      })
      .catch((e: unknown) => {
        if (!cancelled) setState(failure(e));
      });
    return () => {
      cancelled = true;
    };
  }, [id, navigate, reload]);

  const onNavigate = useCallback(
    (entityId: string) => {
      getEntity(entityId)
        .then((detail) => navigate(entityPath(detail)))
        .catch((e: unknown) => setStatus(`Navigation failed: ${describeError(e)}`));
    },
    [navigate],
  );

  if (state.kind === "loading") {
    return (
      <div className={pageStyles.wrap}>
        <Spinner label="Loading entity" />
      </div>
    );
  }
  if (state.kind === "error") {
    return (
      <div className={pageStyles.wrap}>
        <EmptyState
          title={state.title}
          description={state.description}
          tone="error"
          action={{ label: "Back to Browse", onClick: () => navigate("/browse") }}
        />
      </div>
    );
  }

  const { view, tensions } = state;
  const open = (p: ViewPassage) =>
    setPassage({
      chunkId: p.chunk_id,
      span:
        p.span_start !== null && p.span_end !== null
          ? { start: p.span_start, end: p.span_end }
          : undefined,
      title: p.doc_title,
      displayTitle: p.display_title,
      docId: p.doc_id,
    });

  return (
    <div className={pageStyles.wrap}>
      <PageHeader title={<span dir="auto">{view.canonical_name}</span>}>
        <div className={pageStyles.entityTop}>
          <Badge tone="accent">{view.entity_class}</Badge>
          <Badge>{view.entity_type}</Badge>
        </div>
      </PageHeader>

      <ScopeNote />
      <StatusLine tone="info">
        {view.past_page_id
          ? "This entity has no page at present. "
          : "No page has been written for this entity. "}
        This is a list taken directly from the documents.
        {view.past_page_id && (
          <>
            {" "}
            <Link to={`/pages/${encodeURIComponent(view.past_page_id)}`}>History of its page</Link>
          </>
        )}
      </StatusLine>
      {status && <StatusLine tone="error">{status}</StatusLine>}

      <div className={pageStyles.layout}>
        <div className={pageStyles.main}>
          {view.names.length > 0 && (
            <Section title="Also written as" empty={null} cut={view.names_truncated}>
              <ul className={styles.names}>
                {view.names.map((n) => (
                  <li key={n.name}>
                    <Button size="sm" title="Open passage" onClick={() => open(n)}>
                      <bdi dir="auto">{n.name}</bdi>
                    </Button>
                  </li>
                ))}
              </ul>
            </Section>
          )}

          <Section
            title="Properties"
            empty={view.facts.length === 0 ? "No facts about it are recorded." : null}
            cut={view.facts_truncated}
          >
            <Rows caption="Properties" head={["Attribute", "Value", "Sources"]}>
              {view.facts.map((f) => (
                <tr key={f.sources[0].claim_id}>
                  <td dir="auto">{f.property}</td>
                  <td>
                    <bdi dir="auto" lang={f.language}>
                      {f.value}
                    </bdi>
                    {f.negative_note && (
                      <>
                        {" — "}
                        <bdi dir="auto" lang={f.language}>
                          {f.negative_note}
                        </bdi>
                      </>
                    )}
                    {f.advisory && (
                      <>
                        {" "}
                        <Advisory />
                      </>
                    )}
                  </td>
                  <td>
                    <Sources sources={f.sources} open={open} />
                  </td>
                </tr>
              ))}
            </Rows>
          </Section>

          <Section
            title="Relations"
            empty={
              view.relations.length === 0 ? "No relations to other entities are recorded." : null
            }
            cut={view.relations_truncated}
          >
            <Rows caption="Relations" head={["Relation", "Entity", "Sources"]}>
              {view.relations.map((r) => (
                <tr key={`${r.direction}-${r.predicate}-${r.other_id}`}>
                  <td>
                    <span aria-hidden="true">{r.direction === "out" ? "→" : "←"} </span>
                    {r.predicate}
                    {r.direction === "in" && <span className={styles.hidden}> (incoming)</span>}
                  </td>
                  <td>
                    <Link to={`/entities/${encodeURIComponent(r.other_id)}`}>
                      <bdi dir="auto">{r.other_name}</bdi>
                    </Link>
                  </td>
                  <td>
                    <Sources sources={r.sources} open={open} />
                  </td>
                </tr>
              ))}
            </Rows>
          </Section>

          <Section
            title="Documents"
            empty={view.documents.length === 0 ? "No document names it now." : null}
            cut={view.documents_truncated}
          >
            <ul className={styles.documents}>
              {view.documents.map((d) => (
                <li key={d.doc_id} className={styles.where}>
                  <span className={styles.doc}>
                    <DocName name={d.doc_title} title={d.display_title} inline />
                  </span>
                  <span className={styles.note}>
                    {d.passages} passage{d.passages === 1 ? "" : "s"}
                  </span>
                  <Button size="sm" onClick={() => open(d)}>
                    Open passage
                  </Button>
                </li>
              ))}
            </ul>
          </Section>
        </div>

        <EntitySide
          entityId={view.entity_id}
          tensions={tensions}
          onNavigate={onNavigate}
          onSplit={() => setReload((n) => n + 1)}
        />
      </div>

      <PassageModal target={passage} onClose={() => setPassage(null)} />
    </div>
  );
}
