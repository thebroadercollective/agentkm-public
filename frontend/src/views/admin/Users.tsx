// Users / Roles admin tab (Wave 6a Task B9 — FR-A2, addendum M9).
//
// Lists every user with their role and their tension-adjudication capability
// (`can_adjudicate`), and lets an admin grant or revoke that capability via
// POST /admin/users/{id}/adjudicate. Two things the design mandates are made
// legible in the UI, not just enforced on the server:
//
//   * Audited (invariant 3 / M9): every grant/revoke is written to the audit
//     log in the mutation's own transaction. The page intro and the confirm
//     dialog both say so, and the required audit note travels with the call.
//   * Two-role model preserved (FR-A2 / M9): `can_adjudicate` is a CAPABILITY,
//     not a third role — a granted user stays role `user`. The dialog states
//     this explicitly so an admin never reads the grant as a promotion.
//
// Admin-only surface: a non-admin hitting the underlying route gets 403, and
// the tab self-gates to an admin-only message (constraint 11 — every view
// self-gates rather than the shell going dark).
import { useCallback, useEffect, useState } from "react";

import { ApiError, listAdminUsers, setUserAdjudicate } from "../../api/client";
import { Badge, Button, EmptyState, Modal, Spinner, StatusLine, Table } from "../../components/ui";
import type { TableColumn } from "../../components/ui";
import type { AdminUserRow } from "../../api/types";
import styles from "./Users.module.css";
import {
  DeleteUserDialog,
  NumbersDialog,
  StoreDialog,
  StoreSummary,
  type StoreTarget,
} from "./UserStore";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** Display name, falling back to the opaque user_id when `display` is null. */
function label(u: AdminUserRow): string {
  return u.display ?? u.user_id;
}

export function Users() {
  const [users, setUsers] = useState<AdminUserRow[] | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // The user whose capability is being toggled (drives the confirm dialog).
  const [target, setTarget] = useState<AdminUserRow | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const [status, setStatus] = useState<{ tone: "ok" | "error"; message: string } | null>(null);
  // Personal User Stores (session 142 lane E-UI, PUS-T5.3): the store toggle / quota, the numbers view and the
  // user-delete confirm.
  const [storeTarget, setStoreTarget] = useState<StoreTarget | null>(null);
  const [numbersTarget, setNumbersTarget] = useState<StoreTarget | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<StoreTarget | null>(null);
  const storeOf = (u: AdminUserRow): StoreTarget => ({
    user_id: u.user_id,
    label: label(u),
    store: u.store ?? null,
  });

  const load = useCallback(async () => {
    setUsers(null);
    try {
      setUsers(await listAdminUsers());
      setError(null);
      setForbidden(false);
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(describeError(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // The action direction is always the OPPOSITE of the user's current state.
  const grant = target !== null && !target.can_adjudicate;

  const openConfirm = (u: AdminUserRow) => {
    setTarget(u);
    setNote("");
    setFormError(null);
  };

  const closeConfirm = () => {
    if (busy) return;
    setTarget(null);
  };

  const submit = useCallback(async () => {
    if (!target) return;
    const trimmed = note.trim();
    if (!trimmed) {
      setFormError("An audit note is required.");
      return;
    }
    setBusy(true);
    setFormError(null);
    const granting = !target.can_adjudicate;
    try {
      // setUserAdjudicate returns the FULL updated row — reflect it verbatim so
      // the list matches server truth (not an optimistic guess).
      const updated = await setUserAdjudicate(target.user_id, granting, trimmed);
      setUsers((prev) =>
        prev ? prev.map((u) => (u.user_id === updated.user_id ? updated : u)) : prev,
      );
      setStatus({
        tone: "ok",
        message: `${granting ? "Granted tension adjudication to" : "Revoked tension adjudication from"} ${label(updated)}. Recorded in the audit log.`,
      });
      setTarget(null);
    } catch (e) {
      setFormError(e instanceof ApiError ? e.message : describeError(e));
    } finally {
      setBusy(false);
    }
  }, [target, note]);

  if (forbidden) {
    return (
      <section className={styles.page}>
        <h2 className={styles.heading}>Users</h2>
        <EmptyState
          tone="error"
          title="Admin role required"
          description="Managing the tension-adjudication capability is an admin-only action."
        />
      </section>
    );
  }

  const columns: TableColumn<AdminUserRow>[] = [
    {
      key: "user",
      header: "User",
      render: (u) => (
        <span className={styles.who}>
          <span className={styles.whoName}>{label(u)}</span>
          {u.display !== null && <span className={styles.whoId}>{u.user_id}</span>}
        </span>
      ),
    },
    {
      key: "role",
      header: "Role",
      render: (u) => <Badge tone={u.role === "admin" ? "accent" : "neutral"}>{u.role}</Badge>,
    },
    {
      key: "adjudicate",
      header: "Adjudication",
      render: (u) =>
        u.can_adjudicate ? (
          <Badge tone="ok">Can adjudicate</Badge>
        ) : (
          <span className={styles.none}>Not granted</span>
        ),
    },
    {
      key: "store",
      header: "Personal store",
      render: (u) => <StoreSummary store={u.store} />,
    },
    {
      key: "storeActions",
      header: "",
      align: "right",
      render: (u) => (
        <span className={styles.storeActions}>
          <Button size="sm" variant="secondary" onClick={() => setStoreTarget(storeOf(u))}>
            {u.store ? "Store settings" : "Set up store"}
          </Button>
          {u.store && (
            <Button size="sm" variant="ghost" onClick={() => setNumbersTarget(storeOf(u))}>
              Numbers
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={() => setDeleteTarget(storeOf(u))}>
            Delete user
          </Button>
        </span>
      ),
    },
    {
      key: "action",
      header: "",
      align: "right",
      render: (u) => (
        <Button
          size="sm"
          variant={u.can_adjudicate ? "secondary" : "primary"}
          onClick={() => openConfirm(u)}
        >
          {u.can_adjudicate ? "Revoke" : "Grant"}
        </Button>
      ),
    },
  ];

  return (
    <section className={styles.page}>
      <h2 className={styles.heading}>Users</h2>
      <p className={styles.intro}>
        Grant or revoke the tension-adjudication capability. It is a capability, not a role — a
        granted user stays a user. Personal stores: switch one on or off, set its quota, or read its
        numbers (never its contents). Every change is recorded in the audit log.
      </p>

      {status && <StatusLine tone={status.tone}>{status.message}</StatusLine>}

      {error && (
        <EmptyState
          tone="error"
          title="Couldn't load users"
          description={error}
          action={{ label: "Retry", onClick: () => void load() }}
        />
      )}

      {!error && users === null && <Spinner label="Loading users" />}

      {!error && users !== null && (
        <Table
          columns={columns}
          rows={users}
          rowKey={(u) => u.user_id}
          caption="Users"
          emptyMessage="No users yet."
        />
      )}

      <StoreDialog
        target={storeTarget}
        onClose={() => setStoreTarget(null)}
        onSaved={(message) => {
          setStoreTarget(null);
          setStatus({ tone: "ok", message });
          void load();
        }}
      />
      <NumbersDialog target={numbersTarget} onClose={() => setNumbersTarget(null)} />
      <DeleteUserDialog
        target={deleteTarget}
        onClose={() => setDeleteTarget(null)}
        onDone={(message) => {
          setDeleteTarget(null);
          setStatus({ tone: "ok", message });
          void load();
        }}
      />

      <Modal
        open={target !== null}
        onClose={closeConfirm}
        title={grant ? "Grant adjudication" : "Revoke adjudication"}
        footer={
          <>
            <Button variant="ghost" onClick={closeConfirm} disabled={busy}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => void submit()} disabled={busy}>
              {busy ? (grant ? "Granting…" : "Revoking…") : grant ? "Grant" : "Revoke"}
            </Button>
          </>
        }
      >
        {target && (
          <div className={styles.form}>
            <p className={styles.prompt}>
              {grant ? "Grant" : "Revoke"} the tension-adjudication capability{" "}
              {grant ? "for" : "from"} <strong>{label(target)}</strong>?
            </p>
            <p className={styles.fine}>
              Adjudication is a capability, not a role — {label(target)} stays a {target.role}. This
              only affects tension adjudication. The change is recorded in the audit log.
            </p>
            <label className={styles.field}>
              Audit note
              <textarea
                value={note}
                onChange={(e) => setNote(e.target.value)}
                rows={3}
                placeholder="Why is this capability changing?"
              />
            </label>
            {formError && <p className={styles.formError}>{formError}</p>}
          </div>
        )}
      </Modal>
    </section>
  );
}
