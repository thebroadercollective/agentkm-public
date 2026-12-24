// Rail section "Conversations" (session 141, DESIGN §4.4), replacing "Recent" (and "Saved": a saved answer is now a
// starred conversation, R-141-5 S10) while `[conversation].enabled` is on. Newest first; a filter shows all, starred
// or archived ones. Each row: its title (opens /ask/c/<id>), a star, inline rename and archive / restore — no hard
// delete in v1 (R-141-5 S9). Pre-0063 single traces (`materialised: false`) open their trace and have no actions
// (they have no conversation id until a follow-up).
import { type FormEvent, useId, useState } from "react";
import { Link, useLocation } from "react-router-dom";

import type { ConversationPatch, ConversationSummary } from "../../api/types";
import { Icon } from "../ui/Icon";
import { IconButton } from "../ui/IconButton";
import { Segmented } from "../ui/Segmented";
import styles from "./ConversationList.module.css";
import { type ConversationFilter, conversationHref } from "./useConversations";

export interface ConversationListProps {
  items: ConversationSummary[];
  filter: ConversationFilter;
  onFilter: (f: ConversationFilter) => void;
  onUpdate: (id: string, patch: ConversationPatch) => Promise<boolean>;
  open: boolean;
  onToggle: () => void;
}

const FILTERS: { value: ConversationFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "starred", label: "Starred" },
  { value: "archived", label: "Archived" },
];

const EMPTY: Record<ConversationFilter, string> = {
  all: "Your conversations appear here.",
  starred: "Star a conversation to keep it here.",
  archived: "No archived conversations.",
};

function Row({
  c,
  onUpdate,
}: {
  c: ConversationSummary;
  onUpdate: (id: string, patch: ConversationPatch) => Promise<boolean>;
}) {
  const { pathname } = useLocation();
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(c.title);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const inputId = useId();
  const href = conversationHref(c);
  const id = c.conversation_id;
  const active = href !== null && pathname === href.split("#")[0];
  const name = c.title || "Untitled conversation";

  const run = async (patch: ConversationPatch) => {
    if (!id) return false;
    setBusy(true);
    setFailed(false);
    const ok = await onUpdate(id, patch);
    setBusy(false);
    setFailed(!ok);
    return ok;
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const next = title.trim();
    if (!next || next === c.title) {
      setEditing(false);
      setTitle(c.title);
      return;
    }
    if (await run({ title: next })) setEditing(false);
  };

  if (editing) {
    return (
      <li className={styles.row}>
        <form className={styles.rename} onSubmit={submit}>
          <label className="visually-hidden" htmlFor={inputId}>
            Conversation title
          </label>
          <input
            id={inputId}
            className={styles.input}
            value={title}
            maxLength={200}
            autoFocus
            disabled={busy}
            onChange={(e) => setTitle(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                e.preventDefault();
                setEditing(false);
                setTitle(c.title);
              }
            }}
          />
          <IconButton icon="check" label="Save title" size="sm" type="submit" disabled={busy} />
        </form>
        {failed && <p className={styles.error}>Could not rename.</p>}
      </li>
    );
  }

  return (
    <li className={[styles.row, c.starred ? styles.starredRow : ""].filter(Boolean).join(" ")}>
      <div className={styles.line}>
        {href ? (
          <Link
            to={href}
            className={[styles.item, active ? styles.active : ""].filter(Boolean).join(" ")}
            aria-current={active ? "page" : undefined}
            title={name}
          >
            {name}
          </Link>
        ) : (
          <span className={styles.item}>{name}</span>
        )}
        {id && (
          <span className={styles.actions}>
            <button
              type="button"
              className={[styles.act, c.starred ? styles.on : ""].filter(Boolean).join(" ")}
              aria-pressed={c.starred}
              aria-label={c.starred ? `Unstar ${name}` : `Star ${name}`}
              title={c.starred ? "Unstar" : "Star"}
              disabled={busy}
              onClick={() => void run({ starred: !c.starred })}
            >
              <Icon name="saved" size={14} />
            </button>
            <button
              type="button"
              className={styles.act}
              aria-label={`Rename ${name}`}
              title="Rename"
              disabled={busy}
              onClick={() => {
                setTitle(c.title); // re-sync: the title may have changed since mount (U-4)
                setEditing(true);
              }}
            >
              <Icon name="thread" size={14} />
            </button>
            <button
              type="button"
              className={styles.act}
              aria-label={c.archived ? `Restore ${name}` : `Archive ${name}`}
              title={c.archived ? "Restore" : "Archive"}
              disabled={busy}
              onClick={() => void run({ archived: !c.archived })}
            >
              <Icon name={c.archived ? "chevron-left" : "close"} size={14} />
            </button>
          </span>
        )}
      </div>
      {failed && <p className={styles.error}>Could not update.</p>}
    </li>
  );
}

export function ConversationList({
  items,
  filter,
  onFilter,
  onUpdate,
  open,
  onToggle,
}: ConversationListProps) {
  const listId = "rail-conversations";
  return (
    <div className={styles.section}>
      <button
        type="button"
        className={styles.toggle}
        aria-expanded={open}
        aria-controls={listId}
        onClick={onToggle}
      >
        <Icon name={open ? "chevron-down" : "chevron-right"} size={14} />
        <Icon name="thread" size={15} />
        <span>Conversations</span>
        {items.length > 0 && <span className={styles.count}>{items.length}</span>}
      </button>
      {open && (
        <div id={listId} className={styles.body}>
          <Segmented
            options={FILTERS}
            value={filter}
            onChange={onFilter}
            aria-label="Show conversations"
            size="sm"
          />
          <ul className={styles.list} aria-label="Conversations">
            {items.length === 0 && <li className={styles.empty}>{EMPTY[filter]}</li>}
            {items.map((c) => (
              <Row
                key={c.conversation_id ?? `trace:${c.trace_id ?? c.title}`}
                c={c}
                onUpdate={onUpdate}
              />
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
