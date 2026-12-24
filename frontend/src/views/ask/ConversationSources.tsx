// The conversation's sources rail (session 141, DESIGN §4.2): every source by its conversation-GLOBAL number,
// grouped "Cited in this turn" (the selected turn), "Cited earlier" (any other turn), then "In context, not cited"
// (delivered, never cited — collapsed, so its excerpts load only when opened, as on today's rail). Each group is
// today's CitationRail fed a list, so a [n] behaves the same everywhere (select, hover, jump to the text).
import { useEffect, useState } from "react";

import type { Citation } from "../../api/types";
import { CitationRail } from "../../components/CitationRail";
import { Icon } from "../../components/ui";
import type { ConvSource } from "../askReducer";
import styles from "./ConversationSources.module.css";
import { SourceStatus } from "./SourceStatus";
import type { RailGroups } from "./conversationModel";

export interface ConversationSourcesProps {
  groups: RailGroups;
  activeCiteId: number | null;
  activation: number;
  hoverCiteId: number | null;
  onSelect: (n: number) => void;
  onHover: (n: number | null) => void;
  onJumpToText: (n: number) => void;
  /** The selected source (session 141 UIWIRE): its standing — page revision, no longer available — on top. */
  activeSource?: ConvSource | null;
}

const NONE: ReadonlySet<number> = new Set();

export function ConversationSources({
  groups,
  activeCiteId,
  activation,
  hoverCiteId,
  onSelect,
  onHover,
  onJumpToText,
  activeSource = null,
}: ConversationSourcesProps) {
  const [contextOpen, setContextOpen] = useState(false);
  const activeInContext = groups.inContext.some((c) => c.cite_id === activeCiteId);
  useEffect(() => {
    if (activeInContext) setContextOpen(true);
  }, [activeInContext, activation]);

  const rail = (list: Citation[], cited: boolean) => (
    <CitationRail
      citations={list}
      activeCiteId={activeCiteId}
      activation={activation}
      hoverCiteId={hoverCiteId}
      onSelect={onSelect}
      onHover={onHover}
      onJumpToText={cited ? onJumpToText : undefined}
      citedIds={cited ? null : NONE}
    />
  );

  const group = (id: string, title: string, list: Citation[]) =>
    list.length === 0 ? null : (
      <section className={styles.group} aria-labelledby={id}>
        <h3 className={styles.head} id={id}>
          {title} <span className={styles.count}>{list.length}</span>
        </h3>
        {rail(list, true)}
      </section>
    );

  return (
    <div className={styles.sources}>
      <SourceStatus source={activeSource} />
      {group("conv-src-this", "Cited in this turn", groups.thisTurn)}
      {group("conv-src-earlier", "Cited earlier", groups.earlier)}
      {groups.inContext.length > 0 && (
        <section className={styles.group}>
          <button
            type="button"
            className={styles.toggle}
            aria-expanded={contextOpen}
            aria-controls="conv-src-context"
            onClick={() => setContextOpen((o) => !o)}
          >
            <Icon name={contextOpen ? "chevron-down" : "chevron-right"} size={14} />
            In context, not cited <span className={styles.count}>{groups.inContext.length}</span>
          </button>
          {contextOpen ? (
            <div id="conv-src-context">{rail(groups.inContext, false)}</div>
          ) : (
            <p className={styles.note}>Passages the answers were given but do not cite.</p>
          )}
        </section>
      )}
    </div>
  );
}
