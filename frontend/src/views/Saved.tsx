// /saved: the user's saved answers (OI-784) as a full page — open, rename, delete (B3's PATCH / DELETE /saved).
// Session 138 lane L-FIX (frontend review m4): the Save dialog's 409 hint ("Rename it from the Saved list") is
// true now. After any change the shell's rail lists refresh (THREADS_CHANGED_EVENT).
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { ApiError } from "../api/client";
import {
  deleteSaved,
  listConversations,
  listSaved,
  patchConversation,
  renameSaved,
} from "../api/endpoints";
import type { ConversationSummary, SavedAnswer } from "../api/types";
import { formatChromeDateTime } from "../components/chromeLocale";
import { useConversationsLever } from "../components/shell/lever";
import { conversationHref } from "../components/shell/useConversations";
import { notifyThreadsChanged } from "../components/shell/useThreads";
import { Button, Modal, Spinner, StatusLine } from "../components/ui";
import { EmptyState } from "../components/ui/EmptyState";
import { PageHeader } from "../components/ui/PageHeader";
import styles from "./Saved.module.css";

type Load =
  { kind: "loading" } | { kind: "ok"; rows: SavedAnswer[] } | { kind: "error"; message: string };

// Farsi DESIGN §2.10 item 8: the chrome's dates use the pinned chrome locale, never the browser's.
const fmtDate = formatChromeDateTime;

function errText(e: unknown, fallback: string): string {
  if (e instanceof ApiError && e.status === 404) return "This saved answer no longer exists.";
  return e instanceof Error && e.message ? e.message : fallback;
}

function SavedRow({
  row,
  onRenamed,
  onDelete,
}: {
  row: SavedAnswer;
  onRenamed: (r: SavedAnswer) => void;
  onDelete: (r: SavedAnswer) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(row.name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputId = `saved-name-${row.trace_id}`;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const next = name.trim();
    if (!next || next === row.name) {
      setEditing(false);
      setName(row.name);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const updated = await renameSaved(row.trace_id, next);
      onRenamed({ ...row, ...updated, name: updated?.name ?? next });
      setEditing(false);
    } catch (err) {
      setError(errText(err, "The answer could not be renamed."));
    } finally {
      setBusy(false);
    }
  };

  const when = fmtDate(row.created_at);
  return (
    <li className={styles.row}>
      {editing ? (
        <form className={styles.renameForm} onSubmit={submit}>
          <label className="visually-hidden" htmlFor={inputId}>
            Name
          </label>
          <input
            id={inputId}
            className={styles.input}
            value={name}
            maxLength={200}
            autoFocus
            onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                e.preventDefault();
                setEditing(false);
                setName(row.name);
              }
            }}
          />
          <Button size="sm" variant="primary" type="submit" disabled={busy || !name.trim()}>
            {busy ? <Spinner size="sm" label="Saving" /> : null}
            Save
          </Button>
          <Button
            size="sm"
            variant="ghost"
            type="button"
            onClick={() => {
              setEditing(false);
              setName(row.name);
            }}
          >
            Cancel
          </Button>
        </form>
      ) : (
        <div className={styles.main}>
          <Link to={`/ask/${encodeURIComponent(row.trace_id)}`} className={styles.item}>
            {row.name}
          </Link>
          {(row.query && row.query !== row.name) || when ? (
            <p className={styles.meta}>
              {[row.query && row.query !== row.name ? row.query : null, when]
                .filter(Boolean)
                .join(" · ")}
            </p>
          ) : null}
        </div>
      )}
      {!editing && (
        <div className={styles.actions}>
          <Button
            size="sm"
            variant="ghost"
            aria-label={`Rename ${row.name}`}
            onClick={() => setEditing(true)}
          >
            Rename
          </Button>
          <Button
            size="sm"
            variant="ghost"
            aria-label={`Delete ${row.name}`}
            onClick={() => onDelete(row)}
          >
            Delete
          </Button>
        </div>
      )}
      {error && (
        <div className={styles.rowError}>
          <StatusLine tone="error">{error}</StatusLine>
        </div>
      )}
    </li>
  );
}

/** Session 141 (R-141-5 S10, DESIGN §4.4): with `[conversation].enabled` on, /saved lists STARRED CONVERSATIONS
 * (rename / unstar); off, unknown or failed, it is today's saved-answers page. */
export function Saved() {
  const lever = useConversationsLever();
  return lever === true ? <StarredConversations /> : <SavedAnswers />;
}

/** /saved lists what the rail's Starred filter lists: starred, not archived (DESIGN §4.4; review U-3). */
export const STARRED_QUERY = { starred: true, archived: false, limit: 100 } as const;

type StarLoad =
  | { kind: "loading" }
  | { kind: "ok"; rows: ConversationSummary[] }
  | { kind: "error"; message: string };

function StarredRow({
  row,
  onChanged,
}: {
  row: ConversationSummary;
  onChanged: (r: ConversationSummary | null) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(row.title);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const id = row.conversation_id;
  const inputId = `star-title-${id ?? row.trace_id ?? ""}`;
  const href = conversationHref(row);

  const patch = async (p: { title?: string; starred?: boolean }) => {
    if (!id) return;
    setBusy(true);
    setError(null);
    try {
      const updated = await patchConversation(id, p);
      onChanged(updated.starred ? { ...row, title: updated.title, starred: true } : null);
      setEditing(false);
      notifyThreadsChanged();
    } catch (e) {
      setError(
        e instanceof ApiError && e.status === 404
          ? "This conversation no longer exists."
          : e instanceof Error && e.message
            ? e.message
            : "The conversation could not be changed.",
      );
    } finally {
      setBusy(false);
    }
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const next = title.trim();
    if (!next || next === row.title) {
      setEditing(false);
      setTitle(row.title);
      return;
    }
    void patch({ title: next });
  };

  const when = fmtDate(row.updated_at);
  const turns = row.turns === 1 ? "1 turn" : `${row.turns} turns`;
  return (
    <li className={styles.row}>
      {editing ? (
        <form className={styles.renameForm} onSubmit={submit}>
          <label className="visually-hidden" htmlFor={inputId}>
            Title
          </label>
          <input
            id={inputId}
            className={styles.input}
            value={title}
            maxLength={200}
            autoFocus
            onChange={(e) => setTitle(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                e.preventDefault();
                setEditing(false);
                setTitle(row.title);
              }
            }}
          />
          <Button size="sm" variant="primary" type="submit" disabled={busy || !title.trim()}>
            {busy ? <Spinner size="sm" label="Saving" /> : null}
            Save
          </Button>
          <Button
            size="sm"
            variant="ghost"
            type="button"
            onClick={() => {
              setEditing(false);
              setTitle(row.title);
            }}
          >
            Cancel
          </Button>
        </form>
      ) : (
        <div className={styles.main}>
          {href ? (
            <Link to={href} className={styles.item}>
              {row.title}
            </Link>
          ) : (
            <span className={styles.item}>{row.title}</span>
          )}
          <p className={styles.meta}>{[turns, when].filter(Boolean).join(" · ")}</p>
        </div>
      )}
      {!editing && id && (
        <div className={styles.actions}>
          <Button
            size="sm"
            variant="ghost"
            aria-label={`Rename ${row.title}`}
            onClick={() => {
              setTitle(row.title); // the row may have been renamed since this field was last edited (U-4)
              setEditing(true);
            }}
          >
            Rename
          </Button>
          <Button
            size="sm"
            variant="ghost"
            aria-label={`Unstar ${row.title}`}
            disabled={busy}
            onClick={() => void patch({ starred: false })}
          >
            Unstar
          </Button>
        </div>
      )}
      {error && (
        <div className={styles.rowError}>
          <StatusLine tone="error">{error}</StatusLine>
        </div>
      )}
    </li>
  );
}

function StarredConversations() {
  const [load, setLoad] = useState<StarLoad>({ kind: "loading" });
  useEffect(() => {
    let cancelled = false;
    listConversations(STARRED_QUERY)
      .then((rows) => !cancelled && setLoad({ kind: "ok", rows: Array.isArray(rows) ? rows : [] }))
      .catch(
        (e: unknown) =>
          !cancelled &&
          setLoad({
            kind: "error",
            message:
              e instanceof Error && e.message
                ? e.message
                : "Starred conversations could not be loaded.",
          }),
      );
    return () => {
      cancelled = true;
    };
  }, []);

  const key = (r: ConversationSummary) => r.conversation_id ?? `trace:${r.trace_id ?? ""}`;
  return (
    <div className={styles.page}>
      <PageHeader title="Saved" description="Starred conversations, newest first." />
      {load.kind === "loading" && <Spinner label="Loading starred conversations" />}
      {load.kind === "error" && <StatusLine tone="error">{load.message}</StatusLine>}
      {load.kind === "ok" && load.rows.length === 0 && (
        <EmptyState
          title="No starred conversations yet"
          description="Star a conversation on the Ask page to keep it here."
        />
      )}
      {load.kind === "ok" && load.rows.length > 0 && (
        <ul className={styles.list} aria-label="Starred conversations">
          {load.rows.map((r) => (
            <StarredRow
              key={key(r)}
              row={r}
              onChanged={(u) =>
                setLoad((l) =>
                  l.kind !== "ok"
                    ? l
                    : {
                        kind: "ok",
                        rows: u
                          ? l.rows.map((x) => (key(x) === key(u) ? u : x))
                          : l.rows.filter((x) => key(x) !== key(r)),
                      },
                )
              }
            />
          ))}
        </ul>
      )}
    </div>
  );
}

/** Today's /saved page (OI-784): saved answers, rename / delete. */
function SavedAnswers() {
  const [load, setLoad] = useState<Load>({ kind: "loading" });
  const [confirm, setConfirm] = useState<SavedAnswer | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const refresh = useCallback(() => {
    let cancelled = false;
    listSaved()
      .then((rows) => !cancelled && setLoad({ kind: "ok", rows: Array.isArray(rows) ? rows : [] }))
      .catch(
        (e: unknown) =>
          !cancelled &&
          setLoad({ kind: "error", message: errText(e, "Saved answers could not be loaded.") }),
      );
    return () => {
      cancelled = true;
    };
  }, []);
  useEffect(() => refresh(), [refresh]);

  const doDelete = async () => {
    if (!confirm) return;
    setDeleting(true);
    setDeleteError(null);
    try {
      await deleteSaved(confirm.trace_id);
      setLoad((l) =>
        l.kind === "ok"
          ? { kind: "ok", rows: l.rows.filter((r) => r.trace_id !== confirm.trace_id) }
          : l,
      );
      setConfirm(null);
      notifyThreadsChanged();
    } catch (e) {
      setDeleteError(errText(e, "The answer could not be deleted."));
    } finally {
      setDeleting(false);
    }
  };

  return (
    <div className={styles.page}>
      <PageHeader title="Saved answers" description="Answers you saved, newest first." />
      {load.kind === "loading" && <Spinner label="Loading saved answers" />}
      {load.kind === "error" && <StatusLine tone="error">{load.message}</StatusLine>}
      {load.kind === "ok" && load.rows.length === 0 && (
        <EmptyState
          title="No saved answers yet"
          description="Save an answer from the Ask page to keep it here."
        />
      )}
      {load.kind === "ok" && load.rows.length > 0 && (
        <ul className={styles.list} aria-label="Saved answers">
          {load.rows.map((r) => (
            <SavedRow
              key={r.trace_id}
              row={r}
              onRenamed={(u) => {
                setLoad((l) =>
                  l.kind === "ok"
                    ? { kind: "ok", rows: l.rows.map((x) => (x.trace_id === u.trace_id ? u : x)) }
                    : l,
                );
                notifyThreadsChanged();
              }}
              onDelete={(row) => {
                setDeleteError(null);
                setConfirm(row);
              }}
            />
          ))}
        </ul>
      )}
      <Modal
        open={confirm !== null}
        onClose={() => setConfirm(null)}
        title="Delete this saved answer?"
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirm(null)}>
              Cancel
            </Button>
            <Button variant="danger" onClick={() => void doDelete()} disabled={deleting}>
              Delete
            </Button>
          </>
        }
      >
        <p className={styles.confirmText}>
          “{confirm?.name}” is removed from your saved answers. The answer itself stays available by
          its trace ID.
        </p>
        {deleteError && <StatusLine tone="error">{deleteError}</StatusLine>}
      </Modal>
    </div>
  );
}
