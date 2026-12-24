// Review view: kind tabs, impact-ordered queue, a rich per-kind consequence
// preview for the focused item (Wave 6a Task A6 — components/ReviewPreview.tsx),
// keyboard shortcuts, and a batch bar with an inline consequence preview.
//
// AUTH (M9 amendment, Wave 6b Task 1H, D-IMPL-66 — supersedes the prior
// admin-only gate C2 Option C): the four claim-layer kinds (entity_provisional/
// entity_merge/attribute_proposal/supersession) — their list/preview/decide/
// batch — stay `require_admin`. `page_diff` publish/keep is now
// `require_reviewer` (`role='admin' OR can_adjudicate`), and `GET
// /admin/review` accepts a non-admin reviewer ONLY when `kind=page_diff`
// exactly (backend: `_require_admin_or_page_diff_kind`, review.py). This view
// takes an `isAdmin` prop (default `true`, so every existing render site/test
// is unaffected) to mirror that split: when `false` it shows ONLY the
// page_diff queue (no tab widget — there is nothing else to switch to) and
// never issues a request the backend would reject.
//
// Kind filtering is SERVER-SIDE (gate C2/m1): each tab refetches `GET
// /admin/review?limit=500&kind=<selected>` (the backend now accepts
// `kind=page_diff` on the LIST route too). The prior approach — one
// `?limit=500` fetch filtered client-side — silently dropped low-impact items
// below the 500-window cutoff once >500 items were open, making them
// permanently unreachable (invariant-8 / completeness gap). The "all" tab omits
// `kind` and still fetches everything up to the window (admin only).
import { useCallback, useEffect, useReducer, useState } from "react";

import { ApiError, api } from "../api/client";
import {
  confirmBody,
  confirmOf,
  confirmReadable,
  refusalOfError,
  refusalText,
  storedVersionOutcomeOfError,
  storedVersionOutcomeText,
} from "../api/removal";
import { ReviewQueue, summarize } from "../components/ReviewQueue";
import type { QueueItem, QueueKind } from "../components/ReviewQueue";
import { ReviewPreview } from "../components/ReviewPreview";
import type { PageDiffArtifactState, RevisionMeta } from "../components/ReviewPreview";
import { describeBasis } from "../components/pageDiffBasis";
import type { DiffView } from "../pages/RevisionDiff";
import type {
  BatchResult,
  DecideAction,
  DecideResult,
  ReviewPreview as PreviewData,
  StandingRecord,
} from "../api/types";
import { Badge } from "../components/ui/Badge";
import { PageHeader } from "../components/ui/PageHeader";
import { Button } from "../components/ui/Button";
import { EmptyState } from "../components/ui/EmptyState";
import { Modal } from "../components/ui/Modal";
import { Spinner } from "../components/ui/Spinner";
import { StatusLine } from "../components/ui/StatusLine";
import { useScope } from "../components/scope/ScopeContext";
import { HELD_REJECT_REASON, corpusVersionRef } from "../components/versionItem";
import { initialReviewNav, keyToIntent, reviewNavReducer } from "./reviewReducer";
import styles from "./Review.module.css";
import { ScopeNote } from "../components/scope/ScopeSelector";

const KINDS_ALL: (QueueKind | "all")[] = [
  "all",
  "entity_provisional",
  "entity_merge",
  "attribute_proposal",
  "attribute_merge",
  "supersession",
  "page_diff",
];

// A delegated (non-admin) reviewer only ever sees page_diff — the backend
// 403s any other kind (or no filter) for them, so there is nothing else to
// offer a tab for.
const KINDS_REVIEWER: (QueueKind | "all")[] = ["page_diff"];

const MAX_BATCH_PREVIEW = 10;

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** What still stands of a person's "these two are different" after the act, in the server's words; none: nothing. */
function standingMessages(res: { standing_records?: StandingRecord[] } | undefined): string[] {
  return (res?.standing_records ?? []).map((r) => r.message);
}

export interface ReviewProps {
  /** `role === 'admin'`. Defaults to `true` so every pre-existing render site
   * (App.tsx before this task, every test in Review.test.tsx) keeps the full
   * admin experience unchanged. Pass `false` for a delegated, non-admin
   * `can_adjudicate` reviewer (M9 amendment, D-IMPL-66) to scope the view to
   * page_diff only. */
  isAdmin?: boolean;
}

export function Review({ isAdmin = true }: ReviewProps) {
  const [kind, setKind] = useState<QueueKind | "all">("all");
  const [items, setItems] = useState<QueueItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [nav, dispatch] = useReducer(reviewNavReducer, initialReviewNav);
  const [preview, setPreview] = useState<PreviewData | null>(null);
  const [diffArtifact, setDiffArtifact] = useState<PageDiffArtifactState | undefined>(undefined);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const { scope } = useScope();
  // W11-DEL DEL-7 (m-10): the corpus version item whose accept (a directed replace) is being confirmed, the error the
  // route answered inside that dialog, and a counter that reads the focused item's preview again (a stale accept).
  const [replaceFor, setReplaceFor] = useState<string | null>(null);
  const [replaceError, setReplaceError] = useState<string | null>(null);
  const [previewNonce, setPreviewNonce] = useState(0);

  // A non-admin reviewer is ALWAYS scoped to page_diff (the backend rejects
  // anything else for them) regardless of whatever the `kind` tab-state
  // happens to hold — there is no tab widget for them to change it with, but
  // computing this explicitly (rather than trusting `kind` defaults to stay
  // "all") means the fetch below can never accidentally request a kind the
  // backend would 403.
  const effectiveKind: QueueKind | "all" = isAdmin ? kind : "page_diff";
  const visibleKinds = isAdmin ? KINDS_ALL : KINDS_REVIEWER;

  // `items` is the server-filtered set for the active tab; counts are only
  // authoritative for a kind we've actually loaded (the whole set on "all", or
  // the selected kind on a per-kind tab) — see the count render guard below.
  const counts: Record<string, number> = {};
  for (const it of items) counts[it.kind] = (counts[it.kind] ?? 0) + 1;

  const load = useCallback(async () => {
    try {
      const qs = new URLSearchParams({ limit: "500" });
      if (effectiveKind !== "all") qs.set("kind", effectiveKind);
      const rows = await api<QueueItem[]>(`/admin/review?${qs.toString()}`);
      setItems(rows);
      setError(null);
      setForbidden(false);
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(`Review fetch failed: ${describeError(e)}`);
    } finally {
      setLoading(false);
    }
  }, [effectiveKind]);

  useEffect(() => {
    void load();
  }, [load]);

  // Kind switch (or a reload that changes the filtered count) reclamps the
  // cursor and drops any stale selection — batch selections don't carry
  // across tabs.
  useEffect(() => {
    dispatch({ type: "reset", count: items.length });
  }, [effectiveKind, items.length]);

  const focused = nav.cursor >= 0 ? items[nav.cursor] : undefined;

  // attribute_merge (OI-130): the swap-winner choice lives HERE, not inside
  // ReviewPreview, because the keyboard accept path is in this view. ReviewPreview
  // reports every toggle change up via onSwapWinnerChange; both sides reset on a new
  // focused item, so `a`/`Enter`/`m` can never merge in a direction the checkbox
  // contradicts.
  const [swapWinner, setSwapWinner] = useState(false);
  useEffect(() => setSwapWinner(false), [focused?.item_id]);

  // Fetch the consequence preview for the focused item (the four non-page_diff
  // kinds only — page_diff has its own effect below).
  useEffect(() => {
    setActionError(null);
    if (!focused || focused.kind === "page_diff") {
      setPreview(null);
      return;
    }
    let cancelled = false;
    api<PreviewData>(`/admin/review/${encodeURIComponent(focused.item_id)}/preview`)
      .then((p) => {
        if (!cancelled) setPreview(p);
      })
      .catch(() => {
        if (!cancelled) setPreview(null);
      });
    return () => {
      cancelled = true;
    };
  }, [focused, previewNonce]);

  // page_diff artefact fetch (M4/D-IMPL-56): `diff_gate` is the ONLY basis that
  // persists a publishable revision — it locates its current + flagged revisions
  // via GET /pages/{id}/revisions, then fetches the structured diff via
  // GET /pages/{id}/diff?from=&to=. Every other basis (`lint`, `overview_degraded`,
  // and any basis the map does not know) files NO revision, so it goes straight to
  // "unavailable" carrying that basis's own remedy text.
  //
  // OI-94: this branch used to test `basis === 'lint'` specifically, so an
  // `overview_degraded` item (which likewise files no revision — synth/revision.py
  // step 2a) fell through to the revision fetch and surfaced "the flagged revision
  // is no longer available — it may already have been published or superseded",
  // framing that invites a reviewer to close a still-degraded page as resolved.
  // The predicate is now `filesRevision`, which fails safe for unknown bases.
  useEffect(() => {
    if (!focused || focused.kind !== "page_diff") {
      setDiffArtifact(undefined);
      return;
    }
    const ref = focused.ref as Record<string, unknown>;
    const pageId = String(ref.page_id ?? "");
    const basisInfo = describeBasis(ref.basis);
    if (!basisInfo.filesRevision) {
      setDiffArtifact({
        status: "unavailable",
        reason: basisInfo.noRevisionReason ?? `${basisInfo.label}: no revision was committed.`,
      });
      return;
    }
    let cancelled = false;
    setDiffArtifact({ status: "loading" });
    (async () => {
      try {
        const revisions = await api<RevisionMeta[]>(
          `/pages/${encodeURIComponent(pageId)}/revisions`,
        );
        if (cancelled) return;
        const current = revisions.find((r) => r.is_current);
        const flagged = revisions.find(
          (r) => r.diff_flagged && r.claim_set_hash === ref.claim_set_hash,
        );
        if (!current || !flagged) {
          setDiffArtifact({
            status: "unavailable",
            reason:
              "The flagged revision is no longer available — it may already have been " +
              "published or superseded by a newer regen.",
          });
          return;
        }
        if (current.rev === flagged.rev) {
          setDiffArtifact({ status: "unavailable", reason: "This revision is already current." });
          return;
        }
        const diff = await api<DiffView>(
          `/pages/${encodeURIComponent(pageId)}/diff?from=${current.rev}&to=${flagged.rev}`,
        );
        if (!cancelled) setDiffArtifact({ status: "ready", diff });
      } catch (e) {
        if (!cancelled) setDiffArtifact({ status: "error", message: describeError(e) });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [focused]);

  // `opts.swapWinner` is attribute_merge-only (OI-130): the trigram discovery arm
  // orders its pair by attribute_id, so which name survives is an accident of UUID
  // order — the reviewer inverts it here. Omitted for every other kind (and for the
  // keyboard path), so the backend default `swap_winner=false` applies.
  const decide = useCallback(
    async (itemId: string, action: DecideAction, opts?: { swapWinner?: boolean }) => {
      setActionError(null);
      setBusy(true);
      try {
        const res = await api<DecideResult>(`/admin/review/${encodeURIComponent(itemId)}/decide`, {
          method: "POST",
          body: JSON.stringify(opts?.swapWinner ? { action, swap_winner: true } : { action }),
        });
        setNotice([`${action} applied.`, ...standingMessages(res)].join(" "));
        void load();
      } catch (e) {
        setActionError(e instanceof ApiError ? e.message : describeError(e));
      } finally {
        setBusy(false);
      }
    },
    [load],
  );

  // W11-DEL DEL-7 (m-10; K3 L6 AL-6.6): the ONE entry of every decide, from a button or a key. A corpus version item's
  // accept removes the stored version, so it asks once (the dialog below) and never posts a bare accept; it waits for
  // the preview that names the counts it must confirm. A HELD version is not rejected (the route refuses it).
  const requestDecide = useCallback(
    (item: QueueItem, action: DecideAction, opts?: { swapWinner?: boolean }) => {
      if (corpusVersionRef(item, scope) !== null) {
        const replace = preview?.item_id === item.item_id ? preview.replace : undefined;
        if (action === "accept") {
          // the Accept button says why it is not offered (REVIEW-DEL7 m-4: also without its two counts)
          if (
            replace === undefined ||
            !confirmReadable({
              documents: replace.confirm_documents,
              passages: replace.confirm_passages,
            })
          )
            return;
          setReplaceError(null);
          setReplaceFor(item.item_id);
          return;
        }
        if (action === "reject" && replace?.held) {
          setActionError(HELD_REJECT_REASON);
          return;
        }
      }
      void decide(item.item_id, action, opts);
    },
    [scope, preview, decide],
  );

  const replaceItem =
    replaceFor === null ? undefined : items.find((it) => it.item_id === replaceFor);
  const replacePreviewSeen =
    replaceFor !== null && preview?.item_id === replaceFor ? preview.replace : undefined;
  // REVIEW-DEL7 m-4: a preview without its two counts confirms nothing (the accept is never sent without them).
  const replacePreview =
    replacePreviewSeen &&
    confirmReadable({
      documents: replacePreviewSeen.confirm_documents,
      passages: replacePreviewSeen.confirm_passages,
    })
      ? replacePreviewSeen
      : undefined;

  const confirmReplace = useCallback(async () => {
    if (replaceFor === null || replacePreview === undefined) return;
    setReplaceError(null);
    setBusy(true);
    try {
      await api(`/admin/review/${encodeURIComponent(replaceFor)}/decide`, {
        method: "POST",
        body: JSON.stringify({ action: "accept", ...confirmBody(confirmOf(replacePreview)) }),
      });
      setReplaceFor(null);
      setNotice(
        replacePreview.old_exists
          ? "Replaced: the stored version was removed and the newer version enters processing."
          : "Accepted: the newer version enters processing.",
      );
      void load();
    } catch (e) {
      // The route's 409s in plain words: a refusal of the removal (switched off, stale counts, ...) by its token, or
      // the stored version's own outcome when the removal ran and did not remove it (busy, ...: REVIEW-DEL7 m-5);
      // the direction's own 409s (no longer waits, stale item) are already sentences. Nothing changed either way.
      const r = refusalOfError(e);
      const o = r === null ? storedVersionOutcomeOfError(e) : null;
      setReplaceError(
        r !== null ? refusalText(r) : o !== null ? storedVersionOutcomeText(o) : describeError(e),
      );
      if (e instanceof ApiError && e.status === 409 && r !== "removal_disabled") {
        // REVIEW-DEL7 m-3: the refused counts leave the dialog while the preview is read again.
        setPreview(null);
        setPreviewNonce((n) => n + 1);
      }
    } finally {
      setBusy(false);
    }
  }, [replaceFor, replacePreview, load]);

  const publishPageDiff = useCallback(
    async (itemId: string) => {
      setActionError(null);
      setBusy(true);
      try {
        await api(`/review/${encodeURIComponent(itemId)}/publish`, { method: "POST" });
        setNotice("Published the flagged revision.");
        void load();
      } catch (e) {
        setActionError(e instanceof ApiError ? e.message : describeError(e));
      } finally {
        setBusy(false);
      }
    },
    [load],
  );

  const keepPageDiff = useCallback(
    async (itemId: string) => {
      setActionError(null);
      setBusy(true);
      try {
        await api(`/review/${encodeURIComponent(itemId)}/keep`, { method: "POST" });
        setNotice("Kept the prior revision.");
        void load();
      } catch (e) {
        setActionError(e instanceof ApiError ? e.message : describeError(e));
      } finally {
        setBusy(false);
      }
    },
    [load],
  );

  const runBatch = useCallback(
    async (action: DecideAction) => {
      if (nav.selected.length === 0) return;
      try {
        const res = await api<BatchResult>("/admin/review/batch", {
          method: "POST",
          body: JSON.stringify({ item_ids: nav.selected, action }),
        });
        setNotice(
          [
            `Batch ${action}: ${res.decided.length} decided, ${res.failed.length} failed.`,
            ...res.failed.flatMap(standingMessages),
          ].join(" "),
        );
        dispatch({ type: "clear-selection" });
        void load();
      } catch (e) {
        setError(`Batch failed: ${describeError(e)}`);
      }
    },
    [nav.selected, load],
  );

  // Keyboard shortcuts (reviewReducer.keyToIntent — the SINGLE keyboard
  // authority for this view; page_diff's a/enter/s route to publish/keep
  // instead of the generic decide endpoint, per keyToIntent's page_diff mode).
  useEffect(() => {
    function onKey(ev: KeyboardEvent) {
      // A decide/publish/keep is in flight — swallow keystrokes so a fast
      // double-press can't fire a second mutation on an already-transitioned
      // item (the spurious-409 flash, gate m1).
      if (busy || replaceFor !== null) return;
      const target = ev.target as HTMLElement | null;
      if (target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;
      const intent = keyToIntent(ev.key, focused?.kind ?? null);
      if (intent.kind === "none") return;
      ev.preventDefault();
      if (intent.kind === "navigate")
        dispatch({ type: "navigate", delta: intent.delta, count: items.length });
      else if (intent.kind === "toggle-select" && focused) {
        // W11-DEL DEL-7 (m-10): a corpus version item never joins a batch (its checkbox is disabled too).
        if (corpusVersionRef(focused, scope) === null)
          dispatch({ type: "toggle", id: focused.item_id });
      } else if (intent.kind === "decide" && focused)
        requestDecide(
          focused,
          intent.action,
          // Only an ACCEPT can swap (reject/defer have no direction), and only for
          // attribute_merge.
          intent.action === "accept" && focused.kind === "attribute_merge" && swapWinner
            ? { swapWinner: true }
            : undefined,
        );
      else if (intent.kind === "page-diff" && focused) {
        if (intent.action === "publish") {
          // Mirror ReviewPreview's publishDisabled (ReviewPreview.tsx:205):
          // a lint-basis item (diffArtifact.status === 'unavailable') or a
          // still-loading diff_gate item must not be publishable from the
          // keyboard either — otherwise 'a'/Enter bypasses the exact guard
          // the disabled Publish button enforces, firing a 422 for a
          // lint-basis item or publishing before the diff has loaded.
          if (diffArtifact !== undefined && diffArtifact.status !== "ready") return;
          void publishPageDiff(focused.item_id);
        } else void keepPageDiff(focused.item_id);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [
    focused,
    items.length,
    requestDecide,
    publishPageDiff,
    keepPageDiff,
    busy,
    diffArtifact,
    swapWinner,
    replaceFor,
    scope,
  ]);

  if (forbidden)
    return (
      <div className={styles.page}>
        {isAdmin ? (
          <EmptyState
            title="Admin access required"
            description="Sign in as an admin to review the queue."
            tone="error"
          />
        ) : (
          <EmptyState
            title="Reviewer access required"
            description="Reviewing page updates needs the admin role or a can_adjudicate grant."
            tone="error"
          />
        )}
      </div>
    );

  const selectedItems = nav.selected
    .map((id) => items.find((it) => it.item_id === id))
    .filter((it): it is QueueItem => it !== undefined);

  return (
    <div className={styles.page}>
      <PageHeader
        title={isAdmin ? "Review queue" : "Page reviews"}
        description={
          isAdmin
            ? undefined
            : "Page updates flagged for review: accept, keep the current version, or apply the update to a topic page."
        }
      />
      {/* PUS-P5-X4: in scope mine this is the owner's own queue (his store's items only). */}
      <ScopeNote />
      {visibleKinds.length > 1 && (
        <div className={styles.tabs} role="tablist">
          {visibleKinds.map((k) => (
            <button
              key={k}
              type="button"
              role="tab"
              aria-selected={effectiveKind === k}
              className={effectiveKind === k ? styles.activeTab : styles.tab}
              onClick={() => setKind(k)}
            >
              {k}
              {/* Count is only accurate for a kind we've loaded: every kind on
                  the "all" tab, or just the selected kind on a per-kind tab.
                  Showing a stale "(0)" for the others would be a discoverability
                  anti-pattern, so omit it. */}
              {k !== "all" && (effectiveKind === "all" || k === effectiveKind) && (
                <span className={styles.count}> ({counts[k] ?? 0})</span>
              )}
            </button>
          ))}
        </div>
      )}

      {error && <StatusLine tone="error">{error}</StatusLine>}
      {notice && <StatusLine tone="ok">{notice}</StatusLine>}

      {selectedItems.length > 0 && (
        <div className={styles.batchbar}>
          <div className={styles.batchSummary}>
            <strong>{selectedItems.length} selected</strong>
            <ul className={styles.batchList}>
              {selectedItems.slice(0, MAX_BATCH_PREVIEW).map((it) => (
                <li key={it.item_id}>
                  <Badge tone="neutral">{it.kind}</Badge> {summarize(it, scope)}
                </li>
              ))}
              {selectedItems.length > MAX_BATCH_PREVIEW && (
                <li>…and {selectedItems.length - MAX_BATCH_PREVIEW} more</li>
              )}
            </ul>
          </div>
          <div className={styles.batchActions}>
            <Button variant="primary" size="sm" onClick={() => void runBatch("accept")}>
              Accept all
            </Button>
            <Button variant="danger" size="sm" onClick={() => void runBatch("reject")}>
              Reject all
            </Button>
            <Button variant="ghost" size="sm" onClick={() => void runBatch("defer")}>
              Defer all
            </Button>
            <Button variant="ghost" size="sm" onClick={() => dispatch({ type: "clear-selection" })}>
              Clear
            </Button>
          </div>
        </div>
      )}

      {loading ? (
        <Spinner label="Loading review queue…" />
      ) : (
        <div className={styles.split}>
          <div className={styles.list}>
            <ReviewQueue
              items={items}
              cursor={nav.cursor}
              selected={nav.selected}
              onFocus={(i) => dispatch({ type: "focus", index: i })}
              onToggle={(id) => dispatch({ type: "toggle", id })}
            />
          </div>
          <aside className={styles.detail}>
            {focused ? (
              <ReviewPreview
                item={focused}
                preview={preview}
                diffArtifact={diffArtifact}
                busy={busy}
                actionError={actionError}
                onDecide={(action, opts) => requestDecide(focused, action, opts)}
                onSwapWinnerChange={setSwapWinner}
                onPublish={() => void publishPageDiff(focused.item_id)}
                onKeep={() => void keepPageDiff(focused.item_id)}
              />
            ) : (
              <p className={styles.hint}>Select an item to preview its consequences.</p>
            )}
          </aside>
        </div>
      )}

      <Modal
        open={replaceFor !== null}
        onClose={() => !busy && setReplaceFor(null)}
        title="Replace the stored version"
        footer={
          <>
            <Button variant="ghost" disabled={busy} onClick={() => setReplaceFor(null)}>
              Cancel
            </Button>
            <Button
              variant="danger"
              disabled={busy || replacePreview === undefined}
              onClick={() => void confirmReplace()}
            >
              {replacePreview?.old_exists === false
                ? "Let the newer version in"
                : "Replace the stored version"}
            </Button>
          </>
        }
      >
        {replaceItem && <p className={styles.hint}>{summarize(replaceItem, scope)}</p>}
        {replacePreview === undefined ? (
          <Spinner label="Reading what accepting would remove" />
        ) : replacePreview.old_exists ? (
          <p data-testid="replace-confirm-values">
            Accepting this newer version removes the stored version from the knowledge base:{" "}
            <strong>
              {replacePreview.confirm_documents} document
              {replacePreview.confirm_documents === 1 ? "" : "s"} with{" "}
              {replacePreview.confirm_passages} passage
              {replacePreview.confirm_passages === 1 ? "" : "s"}
            </strong>
            , {replacePreview.facts} facts and {replacePreview.relations} relations;{" "}
            {replacePreview.pages_touched} published page(s) cite it and are rebuilt or taken off.
            The newer version then enters processing. This cannot be undone.
          </p>
        ) : (
          <p data-testid="replace-confirm-values">
            The stored version is already gone, so accepting removes nothing: the newer version
            enters processing.
          </p>
        )}
        {replaceError && <StatusLine tone="error">{replaceError}</StatusLine>}
      </Modal>
    </div>
  );
}
