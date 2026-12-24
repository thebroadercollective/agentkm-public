// Rich per-kind consequence preview for the focused Review-queue row (Wave 6a
// Task A6). Replaces the Wave-4 raw `JSON.stringify(preview)` dump with a
// human-readable rendering of "what this item means and what accepting/
// publishing it will do", for all FIVE review kinds (M4): the four Wave-4
// claim-layer kinds (via `GET /admin/review/{id}/preview`'s per-kind fields)
// plus `page_diff` (a side-by-side revision-diff artefact, M4/D-IMPL-56).
//
// Presentational only — Review.tsx (the view) owns ALL fetching/mutation
// (the generic preview fetch, the page_diff revisions+diff fetch, and every
// POST); this component receives fully-formed props and calls back via
// onDecide/onPublish/onKeep. This mirrors the codebase's existing
// view-fetches/component-renders convention (ReviewQueue, QuarantineTable).
import { useEffect, useState } from "react";
import type {
  DecideAction,
  ReviewPreview as PreviewData,
  VersionReplacePreview,
} from "../api/types";
import { confirmReadable } from "../api/removal";
import { DocName } from "./DocName";
import type { QueueItem } from "./ReviewQueue";
import { useScope } from "./scope/ScopeContext";
import { HELD_REJECT_REASON, corpusVersionRef } from "./versionItem";
import { RevisionDiff } from "../pages/RevisionDiff";
import type { DiffView } from "../pages/RevisionDiff";
import { Badge } from "./ui/Badge";
import { Button } from "./ui/Button";
import { Card } from "./ui/Card";
import { Spinner } from "./ui/Spinner";
import { StatusLine } from "./ui/StatusLine";
import { summarize } from "./ReviewQueue";
import { describeBasis } from "./pageDiffBasis";
import styles from "./ReviewPreview.module.css";

/** GET /pages/{id}/revisions row (mirrors src/km/api/pages.py's RevisionMeta;
 * not in api/types.ts yet — defined locally, same rationale as QueueKind in
 * ReviewQueue.tsx). */
export interface RevisionMeta {
  rev: number;
  claim_set_hash: string;
  generator_version: string;
  diff_flagged: boolean;
  is_current: boolean;
  created_at: string | null;
}

/** The page_diff artefact-fetch state machine Review.tsx drives (revisions ->
 * locate the flagged rev -> diff against current). A `lint`-basis item never
 * has a publishable revision (D-IMPL-56) and goes straight to `unavailable`. */
export type PageDiffArtifactState =
  | { status: "loading" }
  | { status: "unavailable"; reason: string }
  | { status: "ready"; diff: DiffView }
  | { status: "error"; message: string };

export interface ReviewPreviewProps {
  item: QueueItem;
  /** GET /admin/review/{id}/preview payload — meaningful for the four
   * non-page_diff kinds; null while loading. */
  preview: PreviewData | null;
  /** page_diff only — undefined for the other four kinds. */
  diffArtifact?: PageDiffArtifactState;
  /** true while a decide/publish/keep POST is in flight — disables actions. */
  busy: boolean;
  /** surfaces a 422 (lint-basis publish) / 409 (stale rev, or already-decided)
   * with the backend's own clear message (D-IMPL-56). */
  actionError?: string | null;
  /** `opts.swapWinner` is attribute_merge-only (OI-130) — see the swap toggle below. */
  onDecide: (action: DecideAction, opts?: { swapWinner?: boolean }) => void;
  /** attribute_merge only (OI-130): reports every change of the swap-winner toggle to
   * the view, because the KEYBOARD accept path lives there. Without this the toggle is
   * component-local and `a`/`Enter`/`m` would merge in the ref's direction while the box
   * reads checked — a silently wrong outcome, which is the exact failure class this
   * queue exists to prevent. */
  onSwapWinnerChange?: (swapWinner: boolean) => void;
  onPublish: () => void;
  onKeep: () => void;
}

function EntityBriefCard({
  title,
  entity,
}: {
  title: string;
  entity: PreviewData["left"] | PreviewData["right"] | PreviewData["entity"];
}) {
  return (
    <Card>
      <h4 className={styles.cardTitle}>{title}</h4>
      {entity ? (
        <>
          <p className={styles.name} dir="auto">
            {entity.canonical_name}
          </p>
          <p className={styles.meta}>
            {entity.claim_count} claim(s)
            {entity.status ? ` · ${entity.status}` : ""}
          </p>
          {entity.aliases.length > 0 && (
            <p className={styles.meta}>aka {entity.aliases.join(", ")}</p>
          )}
        </>
      ) : (
        <p className={styles.meta}>entity not found (may have been merged/removed)</p>
      )}
    </Card>
  );
}

function AttributeBriefCard({
  title,
  attribute,
  samples,
}: {
  title: string;
  attribute: PreviewData["winner_attribute"];
  samples: string[];
}) {
  return (
    <Card>
      <h4 className={styles.cardTitle}>{title}</h4>
      {attribute ? (
        <>
          <p className={styles.name} dir="auto">
            {attribute.canonical_name}
          </p>
          <p className={styles.meta}>
            {attribute.value_type}
            {attribute.canonical_unit ? ` (${attribute.canonical_unit})` : ""} · {attribute.status}
          </p>
          {samples.length > 0 ? (
            <p className={styles.meta}>values: {samples.join(", ")}</p>
          ) : (
            <p className={styles.meta}>no sample values</p>
          )}
        </>
      ) : (
        <p className={styles.meta}>attribute not found (may already have been merged)</p>
      )}
    </Card>
  );
}

function ClaimList({
  claims,
}: {
  claims: { claim_id: string; quote: string; value_raw: string; value_display?: string }[];
}) {
  if (claims.length === 0) return <p className={styles.meta}>No sample claims.</p>;
  return (
    <ul className={styles.claimList}>
      {claims.map((c) => (
        <li key={c.claim_id}>
          <span className={styles.value}>{c.value_display ?? c.value_raw}</span> — <q>{c.quote}</q>
        </li>
      ))}
    </ul>
  );
}

function PoleList({ poles }: { poles: NonNullable<PreviewData["poles"]> }) {
  if (poles.length === 0) return <p className={styles.meta}>No poles to show.</p>;
  return (
    <ul className={styles.claimList}>
      {poles.map((p) => (
        <li key={p.claim_id}>
          <span className={styles.value}>{p.value_display ?? p.value_raw}</span> — <q>{p.quote}</q>
          <span className={styles.meta}>
            {" "}
            (<DocName name={p.doc_title} title={p.display_title} inline />, tier {p.authority_tier}
            {p.advisory ? ", advisory" : ""})
          </span>
        </li>
      ))}
    </ul>
  );
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** W11-DEL DEL-7 (m-10): what accepting a corpus version item removes (km.api.review._replace_preview). */
export function VersionReplaceBody({ replace }: { replace: VersionReplacePreview | undefined }) {
  if (!replace) {
    return (
      <StatusLine tone="warn">
        This server cannot show what accepting would remove, so accepting is not offered here.
        Accepting a newer version removes the stored version.
      </StatusLine>
    );
  }
  return (
    <Card>
      <div data-testid="version-replace">
        <h4 className={styles.cardTitle}>Accepting replaces the stored version</h4>
        {replace.old_exists ? (
          <p className={styles.meta}>
            It removes {plural(replace.confirm_documents, "document", "documents")} (attachments
            included) with {plural(replace.confirm_passages, "passage", "passages")},{" "}
            {plural(replace.facts, "fact", "facts")} and{" "}
            {plural(replace.relations, "relation", "relations")}.{" "}
            {plural(replace.pages_touched, "published page cites", "published pages cite")} it; they
            are rebuilt or taken off. Past answers keep their citations, shown as source removed.
          </p>
        ) : (
          <p className={styles.meta}>
            The stored version is already gone: accepting lets the newer version in and removes
            nothing.
          </p>
        )}
        <p className={styles.meta}>
          {replace.held
            ? "The newer version is held: nothing of it is processed until it is directed."
            : "The newer version was processed already (it arrived while versions were not held)."}
        </p>
      </div>
    </Card>
  );
}

function KindBody({ item, preview }: { item: QueueItem; preview: PreviewData | null }) {
  const { scope } = useScope();
  if (preview === null) return <Spinner label="Loading preview…" />;

  switch (item.kind) {
    case "entity_provisional":
      return (
        <>
          <EntityBriefCard title="Provisional entity" entity={preview.entity} />
          <ClaimList claims={preview.sample_claims ?? []} />
        </>
      );
    case "entity_merge":
      return (
        <>
          <div className={styles.sideBySide}>
            <EntityBriefCard title="Keep (left)" entity={preview.left} />
            <EntityBriefCard title="Absorbed (right)" entity={preview.right} />
          </div>
          {preview.repointed && (
            // OI-559: the right side is a coalesce SURVIVOR — say so, with its status at
            // filing beside its status now, so a provisional survivor is never invisible.
            <p className={styles.meta} data-testid="repointed-flag">
              {preview.repointed.label}: survivor was{" "}
              {preview.repointed.right_status_at_filing ?? "unknown"} at filing
              {preview.right?.status ? `, ${preview.right.status} now` : ""}
            </p>
          )}
        </>
      );
    case "attribute_merge": {
      // Side-by-side, entity_merge template: the judgement is "are these the same
      // attribute?", and the OI-172 screen puts FALSE pairs at the TOP of the
      // similarity ranking (a digit-swap pair scores 1.000) — so the names, the
      // observed values and the screen's own flags are all shown, never the score
      // alone. `direction === 'arbitrary_id_order'` means the trigram arm picked the
      // winner by UUID order; the swap toggle in the action row is the answer to that.
      const ref = item.ref as Record<string, unknown>;
      const flags = (ref.review_flags as string[] | undefined) ?? [];
      const impact = preview.merge_impact;
      return (
        <>
          <div className={styles.sideBySide}>
            <AttributeBriefCard
              title="Keep (winner)"
              attribute={preview.winner_attribute}
              samples={preview.winner_value_samples ?? []}
            />
            <AttributeBriefCard
              title="Absorbed (loser)"
              attribute={preview.loser_attribute}
              samples={preview.loser_value_samples ?? []}
            />
          </div>
          <p className={styles.meta}>
            {String(ref.arm ?? "?")} arm · similarity {String(ref.similarity ?? "?")} ·{" "}
            {String(ref.shared_entities ?? "?")} shared entity(ies) · {String(ref.tier ?? "?")} ·
            winner chosen by {String(ref.direction ?? "?")}
          </p>
          {ref.direction === "language_policy_en_winner" && (
            <StatusLine tone="warn">
              The winner is the English row by language policy (canonical names are English/SI) —
              the merge direction is deliberate here and cannot be swapped.
            </StatusLine>
          )}
          {flags.length > 0 && (
            <StatusLine tone="warn">Screen flags: {flags.join(", ")}</StatusLine>
          )}
          {impact && (
            <p className={styles.meta}>
              Accepting moves {impact.claims_moved} claim(s) across {impact.entities_affected}{" "}
              entity(ies), re-clusters them, and flags any intersecting tensions for re-eval.
              Reversible via `km attributes unmerge`.
            </p>
          )}
        </>
      );
    }
    case "attribute_proposal": {
      const attr = preview.attribute;
      return (
        <>
          <Card>
            <h4 className={styles.cardTitle}>Attribute</h4>
            {attr ? (
              <>
                <p className={styles.name} dir="auto">
                  {attr.canonical_name}
                </p>
                <p className={styles.meta}>
                  {attr.value_type}
                  {attr.canonical_unit ? ` (${attr.canonical_unit})` : ""} · {attr.status}
                </p>
              </>
            ) : (
              <p className={styles.meta}>attribute not found</p>
            )}
          </Card>
          <p className={styles.subhead}>Observed values</p>
          {(preview.value_samples ?? []).length === 0 ? (
            <p className={styles.meta}>No sample values.</p>
          ) : (
            <ul className={styles.claimList}>
              {(preview.value_samples ?? []).map((v) => (
                <li key={v}>{v}</li>
              ))}
            </ul>
          )}
        </>
      );
    }
    case "supersession":
      if (corpusVersionRef(item, scope) !== null) {
        // the preview of THIS item only (the view keeps the last one while the next loads)
        if (preview.item_id !== item.item_id) return <Spinner label="Loading preview…" />;
        return <VersionReplaceBody replace={preview.replace} />;
      }
      return <PoleList poles={preview.poles ?? []} />;
    default:
      return null;
  }
}

function PageDiffBody({
  item,
  diffArtifact,
}: {
  item: QueueItem;
  diffArtifact?: PageDiffArtifactState;
}) {
  const ref = item.ref as Record<string, unknown>;
  const target = ref.topic_slug ? `topic "${String(ref.topic_slug)}"` : "entity page";
  const state = diffArtifact ?? { status: "loading" as const };
  return (
    <>
      {/* OI-94: label from the shared basis map — the old ternary rendered every
          non-lint basis (including overview_degraded) as "Diff-gate flag". */}
      <p className={styles.meta}>
        {describeBasis(ref.basis).label} on {target}
      </p>
      {state.status === "loading" && <Spinner label="Loading revision diff…" />}
      {state.status === "unavailable" && <StatusLine tone="warn">{state.reason}</StatusLine>}
      {state.status === "error" && (
        <StatusLine tone="error">Failed to load the diff: {state.message}</StatusLine>
      )}
      {state.status === "ready" && <RevisionDiff diff={state.diff} />}
    </>
  );
}

export function ReviewPreview({
  item,
  preview,
  diffArtifact,
  busy,
  actionError,
  onDecide,
  onPublish,
  onKeep,
  onSwapWinnerChange,
}: ReviewPreviewProps) {
  const { scope } = useScope();
  const isPageDiff = item.kind === "page_diff";
  const isAttributeMerge = item.kind === "attribute_merge";
  // W11-DEL DEL-7 (m-10): a corpus version item's accept needs the counts its preview shows (the view asks once and
  // sends them); a HELD one may not be rejected (the route refuses it: it is directed instead).
  const version = corpusVersionRef(item, scope) !== null;
  const versionReplace =
    version && preview !== null && preview.item_id === item.item_id ? preview.replace : undefined;
  // REVIEW-DEL7 m-4: a preview without its two counts confirms nothing.
  const acceptBlocked =
    version &&
    (versionReplace === undefined ||
      !confirmReadable({
        documents: versionReplace.confirm_documents,
        passages: versionReplace.confirm_passages,
      }));
  const rejectBlocked = version && versionReplace?.held === true;
  const isMergeKind = item.kind === "entity_merge" || isAttributeMerge;
  // The translation arm's winner is the ENGLISH row by language policy (canonical names
  // are English/SI), so swapping it would canonicalize a Cyrillic name against the
  // registry convention. The choice is only meaningful where the arm picked the winner
  // by UUID order, so the toggle is offered ONLY there.
  const direction = String((item.ref as Record<string, unknown>).direction ?? "");
  const swappable = isAttributeMerge && direction !== "language_policy_en_winner";
  const [swapWinner, setSwapWinner] = useState(false);
  // A new focused item resets the direction choice — carrying a swap across rows
  // would silently invert the NEXT pair's merge. The view resets its own copy on the
  // same key, so the two can never disagree.
  useEffect(() => setSwapWinner(false), [item.item_id]);
  const publishDisabled = busy || (diffArtifact !== undefined && diffArtifact.status !== "ready");

  return (
    <div className={styles.wrap}>
      <h3 className={styles.title}>
        <Badge tone={isPageDiff ? "warn" : "neutral"}>{item.kind}</Badge> {summarize(item, scope)}
      </h3>

      {isPageDiff ? (
        <p className={styles.hint}>a / enter publish new revision · s keep prior · j/k move</p>
      ) : (
        <p className={styles.hint}>
          a / enter accept{version ? " (asks first)" : ""} · {isMergeKind ? "m merge · " : ""}s
          reject · d defer · j/k move
          {isAttributeMerge || version ? "" : " · x select"}
        </p>
      )}

      <div className={styles.actions}>
        {isPageDiff ? (
          <>
            <Button variant="primary" disabled={publishDisabled} onClick={onPublish}>
              Publish new revision
            </Button>
            <Button variant="secondary" disabled={busy} onClick={onKeep}>
              Keep prior
            </Button>
          </>
        ) : (
          <>
            <Button
              variant="primary"
              disabled={busy || acceptBlocked}
              // The opts bag is passed ONLY for attribute_merge — every other kind keeps
              // the original single-argument call shape exactly.
              onClick={() =>
                isAttributeMerge
                  ? onDecide("accept", { swapWinner: swappable && swapWinner })
                  : onDecide("accept")
              }
            >
              Accept
            </Button>
            {swappable && (
              <label className={styles.hint}>
                <input
                  type="checkbox"
                  checked={swapWinner}
                  disabled={busy}
                  onChange={(e) => {
                    setSwapWinner(e.target.checked);
                    onSwapWinnerChange?.(e.target.checked);
                  }}
                />{" "}
                swap winner (keep the right-hand name instead)
              </label>
            )}
            <Button
              variant="danger"
              disabled={busy || rejectBlocked}
              onClick={() => onDecide("reject")}
            >
              Reject
            </Button>
            <Button variant="ghost" disabled={busy} onClick={() => onDecide("defer")}>
              Defer
            </Button>
          </>
        )}
      </div>

      {rejectBlocked && <StatusLine tone="info">{HELD_REJECT_REASON}</StatusLine>}
      {actionError && <StatusLine tone="error">{actionError}</StatusLine>}

      <div className={styles.body}>
        {isPageDiff ? (
          <PageDiffBody item={item} diffArtifact={diffArtifact} />
        ) : (
          <KindBody item={item} preview={preview} />
        )}
      </div>
    </div>
  );
}
