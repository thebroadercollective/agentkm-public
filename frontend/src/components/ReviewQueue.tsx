// Review-queue list: impact-ordered rows with multi-select checkboxes and the
// focused-row highlight. Pure presentational — selection/cursor state and the
// decide callbacks come from the Review view (props). Keyboard handling lives
// in the view (reviewReducer.keyToIntent).
//
// Wave 6a Task A6: widens the Wave-4 four-kind `ReviewItem` with the 5th
// `page_diff` kind (M4). `api/types.ts`'s `ReviewKind` is the Wave-4 contract
// (A1b's "Fixed interfaces" never added `page_diff` there, and this task's
// Owns list excludes api/*  — Global constraint 13: consume api/* read-only),
// so `QueueKind`/`QueueItem` are defined here, locally, as a superset:
// `ReviewItem` (kind: ReviewKind) is structurally assignable to `QueueItem`
// (kind: QueueKind) without a cast, since ReviewKind ⊂ QueueKind.
import type { RequestScope } from "../api/scope";
import type { ReviewItem } from "../api/types";
import { useScope } from "./scope/ScopeContext";
import { VERSION_NO_BATCH_TITLE, corpusVersionRef, isDocumentVersionRef } from "./versionItem";
import { Badge } from "./ui/Badge";
import type { BadgeTone } from "./ui/Badge";
import { EmptyState } from "./ui/EmptyState";
import { describeBasis } from "./pageDiffBasis";
import styles from "./ReviewQueue.module.css";

/** The Wave-4 four kinds plus the Wave-5 `page_diff` kind (M4: five kinds total). */
export type QueueKind = ReviewItem["kind"] | "page_diff";

export interface QueueItem extends Omit<ReviewItem, "kind"> {
  kind: QueueKind;
}

export interface ReviewQueueProps {
  items: QueueItem[];
  cursor: number;
  selected: string[];
  onFocus: (index: number) => void;
  onToggle: (id: string) => void;
}

const KIND_TONE: Record<QueueKind, BadgeTone> = {
  entity_provisional: "neutral",
  entity_merge: "accent",
  attribute_proposal: "neutral",
  // OI-130: the merge tone, shared with entity_merge — both fold one registry row
  // irreversibly-by-default into another and are the queue's highest-stakes kinds.
  attribute_merge: "accent",
  supersession: "neutral",
  page_diff: "warn",
};

/** Kinds the generic /admin/review/batch route 409-rejects, so their row checkbox
 * is disabled: `page_diff` (publish/keep only, M4/D-IMPL-56) and `attribute_merge`
 * (per-pair preview + swap_winner direction choice, OI-130). */
export const NO_BATCH_KINDS: readonly QueueKind[] = ["page_diff", "attribute_merge"];

const NO_BATCH_TITLE: Partial<Record<QueueKind, string>> = {
  page_diff: "page_diff items are actioned individually (publish/keep), not via batch",
  attribute_merge:
    "attribute_merge items are decided one at a time — the side-by-side preview and the merge direction are the point",
};

/** A short human summary of an item's ref, per kind. `scope` `mine` keeps today's words for every item (a personal
 * store's own version item reads as it always has). */
export function summarize(item: QueueItem, scope?: RequestScope): string {
  const ref = item.ref as Record<string, unknown>;
  switch (item.kind) {
    case "entity_provisional":
      return `provisional "${ref.surface ?? "?"}" (${ref.language ?? "?"})`;
    case "entity_merge":
      return `merge ← ${String(ref.left_entity_id ?? "?").slice(0, 8)} / ${String(
        ref.right_entity_id ?? "?",
      ).slice(0, 8)} @ ${ref.score ?? "?"}`;
    case "attribute_proposal":
      return `attribute "${ref.surface ?? "?"}" (${ref.value_type_guess ?? "?"})`;
    case "attribute_merge":
      // Names, not ids: the whole judgement is "are these two the same attribute?",
      // and a digit-swap trap (OI-172) is only visible in the surfaces.
      return `merge attr "${ref.winner_name ?? "?"}" ← "${ref.loser_name ?? "?"}" @ ${
        ref.similarity ?? "?"
      } (${ref.arm ?? "?"})`;
    case "supersession":
      // W11-DEL DEL-7 (m-10): intake's {new, old} DOCUMENT item has no basis; it names a newer version.
      if (scope !== "mine" && isDocumentVersionRef(ref))
        return "newer version of a stored document";
      return `supersede (${ref.basis ?? "?"})`;
    case "page_diff": {
      // OI-94: the basis vocabulary is lint | diff_gate | overview_degraded, and the
      // old `lint ? … : 'diff-gate flag'` ternary mislabelled the third one.
      const basis = describeBasis(ref.basis).shortLabel;
      const target = ref.topic_slug ? `topic "${ref.topic_slug}"` : "entity page";
      return `page_diff (${basis}) — ${target}`;
    }
    default:
      return item.kind;
  }
}

export function ReviewQueue({ items, cursor, selected, onFocus, onToggle }: ReviewQueueProps) {
  const { scope } = useScope();
  if (items.length === 0) {
    return (
      <EmptyState
        title="No open items"
        description="Nothing is waiting for review in this kind right now."
      />
    );
  }

  return (
    <table className={styles.table} aria-label="Review queue">
      <thead>
        <tr>
          <th></th>
          <th>Kind</th>
          <th>Summary</th>
          <th>Impact</th>
        </tr>
      </thead>
      <tbody>
        {items.map((it, i) => {
          // W11-DEL DEL-7 (m-10; AL-6.6 / CD-10): the batch route refuses a corpus version item.
          const versionItem = corpusVersionRef(it, scope) !== null;
          const noBatch = NO_BATCH_KINDS.includes(it.kind) || versionItem;
          return (
            <tr
              key={it.item_id}
              className={i === cursor ? styles.focused : undefined}
              aria-selected={i === cursor}
              onClick={() => onFocus(i)}
            >
              <td>
                <input
                  type="checkbox"
                  aria-label={`select ${it.item_id}`}
                  checked={selected.includes(it.item_id)}
                  disabled={noBatch}
                  title={versionItem ? VERSION_NO_BATCH_TITLE : NO_BATCH_TITLE[it.kind]}
                  onChange={(e) => {
                    e.stopPropagation();
                    // Defensive: real browsers never fire click/change on a disabled
                    // input, but jsdom's fireEvent bypasses that suppression — guard
                    // explicitly so no-batch rows can never enter the batch selection.
                    if (noBatch) return;
                    onToggle(it.item_id);
                  }}
                  onClick={(e) => e.stopPropagation()}
                />
              </td>
              <td>
                <Badge tone={KIND_TONE[it.kind]}>{it.kind}</Badge>
              </td>
              <td>{summarize(it, scope)}</td>
              <td className={styles.num}>{it.impact.toFixed(2)}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
