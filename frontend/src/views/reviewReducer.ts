// Pure keyboard + selection state for the Review view. Kept out of the
// component so it is unit-testable (mirrors askReducer.ts). Accept/reject/defer
// (and, for page_diff, publish/keep) are side-effectful (API calls) and live in
// the view; the reducer only tracks the focused row (cursor) and the
// multi-select set, and `keyToIntent` maps a keystroke to a semantic intent the
// view then executes.
import type { DecideAction } from "../api/types";
import { NO_BATCH_KINDS } from "../components/ReviewQueue";
import type { QueueKind } from "../components/ReviewQueue";

export interface ReviewNavState {
  /** Index of the focused row; clamped to [0, count-1] (or -1 when empty). */
  cursor: number;
  /** Multi-selected item_ids (batch bar operates on these). */
  selected: string[];
}

export const initialReviewNav: ReviewNavState = { cursor: 0, selected: [] };

/** Kinds the `m` (merge) accept mnemonic applies to: `entity_merge` and, since
 * OI-130, `attribute_merge` — the two kinds that fold one registry row into
 * another. Every other kind treats `m` as a no-op. */
export const MERGE_KINDS: readonly QueueKind[] = ["entity_merge", "attribute_merge"];

export type ReviewNavAction =
  | { type: "reset"; count: number }
  | { type: "navigate"; delta: number; count: number }
  | { type: "focus"; index: number }
  | { type: "toggle"; id: string }
  | { type: "clear-selection" };

function clamp(index: number, count: number): number {
  if (count <= 0) return -1;
  if (index < 0) return 0;
  if (index >= count) return count - 1;
  return index;
}

export function reviewNavReducer(state: ReviewNavState, action: ReviewNavAction): ReviewNavState {
  switch (action.type) {
    case "reset":
      return { cursor: clamp(state.cursor, action.count), selected: [] };
    case "navigate":
      return { ...state, cursor: clamp(state.cursor + action.delta, action.count) };
    case "focus":
      return { ...state, cursor: action.index };
    case "toggle": {
      const has = state.selected.includes(action.id);
      return {
        ...state,
        selected: has
          ? state.selected.filter((id) => id !== action.id)
          : [...state.selected, action.id],
      };
    }
    case "clear-selection":
      return { ...state, selected: [] };
    default:
      return state;
  }
}

/** Semantic result of a keystroke in the Review list. */
export type ReviewIntent =
  | { kind: "navigate"; delta: number }
  | { kind: "toggle-select" }
  | { kind: "decide"; action: DecideAction }
  /** page_diff (M4/D-IMPL-56): the generic decide/batch path 409-rejects this
   * kind — it transitions ONLY via the dedicated publish/keep routes. */
  | { kind: "page-diff"; action: "publish" | "keep" }
  | { kind: "none" };

/**
 * Keyboard map (plan Task 12 + Wave-6a Task A6/M4): `j/k` navigate, `a`/`Enter`
 * accept, `m` accept for merge kinds only (the merge mnemonic), `s` reject
 * ("split/keep"), `d` defer, space/`x` toggle selection. `itemKind` is the
 * focused row's kind (null when the list is empty) — `m` is a no-op unless it
 * is one of `MERGE_KINDS` (`entity_merge` or, since OI-130, `attribute_merge`).
 *
 * `page_diff` is a DISTINCT keyboard mode (M4): `a`/`Enter` maps to
 * publish-new-revision, `s` maps to keep-prior, and there is no merge/defer/
 * toggle-select (batch and defer are unsupported for this kind — the backend
 * 409-rejects the generic decide/batch path for it, and its row's checkbox is
 * disabled in ReviewQueue for the same reason: it must be actioned per-item).
 */
export function keyToIntent(key: string, itemKind: QueueKind | null): ReviewIntent {
  if (itemKind === "page_diff") {
    switch (key) {
      case "j":
        return { kind: "navigate", delta: 1 };
      case "k":
        return { kind: "navigate", delta: -1 };
      case "a":
      case "Enter":
        return { kind: "page-diff", action: "publish" };
      case "s":
        return { kind: "page-diff", action: "keep" };
      default:
        return { kind: "none" };
    }
  }
  switch (key) {
    case "j":
      return { kind: "navigate", delta: 1 };
    case "k":
      return { kind: "navigate", delta: -1 };
    case "a":
    case "Enter":
      return { kind: "decide", action: "accept" };
    case "m":
      // OI-130: the merge mnemonic covers BOTH merge kinds. `attribute_merge` accepts
      // through the same generic decide route, in the ref's PROPOSED direction — the
      // keyboard path never swaps the winner (that choice needs the side-by-side).
      return itemKind !== null && MERGE_KINDS.includes(itemKind)
        ? { kind: "decide", action: "accept" }
        : { kind: "none" };
    case "s":
      return { kind: "decide", action: "reject" };
    case "d":
      return { kind: "decide", action: "defer" };
    case "x":
    case " ":
      // A kind the batch route 409-rejects must not be selectable from the KEYBOARD
      // either — otherwise x/space bypasses the disabled checkbox ReviewQueue renders
      // for exactly this reason (page_diff has its own mode above; attribute_merge
      // falls through to here, OI-130).
      return itemKind !== null && NO_BATCH_KINDS.includes(itemKind)
        ? { kind: "none" }
        : { kind: "toggle-select" };
    default:
      return { kind: "none" };
  }
}
