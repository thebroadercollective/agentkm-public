// The side column of an entity's page and of its plain view: neighborhood graph, open tensions, the owner's split.
import type { EntityTension } from "../../api/types";
import { EntityGraph } from "../../components/EntityGraph";
import { EntitySplit } from "../../components/scope/EntitySplit";
import { Badge } from "../../components/ui/Badge";
import { EmptyState } from "../../components/ui/EmptyState";
import styles from "./PageView.module.css";

export interface EntitySideProps {
  /** null = a topic page. */
  entityId: string | null;
  tensions: EntityTension[];
  onNavigate: (entityId: string) => void;
  onSplit: () => void;
}

export function EntitySide({ entityId, tensions, onNavigate, onSplit }: EntitySideProps) {
  return (
    <aside className={styles.side}>
      <h2 className={styles.sideHeading}>Neighborhood</h2>
      {entityId ? (
        <EntityGraph entityId={entityId} hops={1} onNavigate={onNavigate} />
      ) : (
        <EmptyState title="No neighborhood graph" description="Topic pages have no entity graph." />
      )}

      <h2 className={styles.sideHeading}>Tensions</h2>
      {!entityId ? (
        <EmptyState
          title="No tensions"
          description="Topic pages carry no per-entity tension list."
        />
      ) : tensions.length === 0 ? (
        <EmptyState
          title="No open tensions"
          description="No tensions are currently visible for this entity."
        />
      ) : (
        <ul className={styles.tensionList} aria-label="Per-entity tensions">
          {tensions.map((t) => (
            <li key={t.tension_id} className={styles.tensionItem}>
              <div className={styles.tensionMeta}>
                <Badge tone="warn">{t.ttype}</Badge>
                <Badge>{t.status}</Badge>
                <span className={styles.tensionImpact}>impact {t.impact.toFixed(2)}</span>
              </div>
              <p className={styles.tensionRationale} title={t.engine_rationale}>
                {t.engine_rationale}
              </p>
            </li>
          ))}
        </ul>
      )}

      {/* PUS-P5-X4: the owner splits a wrong merge in his own store (scope mine only). */}
      {entityId && <EntitySplit entityId={entityId} onSplit={onSplit} />}
    </aside>
  );
}
