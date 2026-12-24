// PUS-T5.1 (session 142 lane E-UI): the scope selector, "Team corpus | My documents", shown only when the user's
// store is enabled (DESIGN 3.1; CONTRACTS C-C 3.3). A conversation's scope is fixed when it is created (C-C 3.6),
// so switching leaves any open conversation, trace or page: the view goes back to a new question in the new scope.
import { useLocation, useNavigate } from "react-router-dom";

import type { RequestScope } from "../../api/scope";
import { Segmented } from "../ui";
import { useScope } from "./ScopeContext";
import styles from "./ScopeSelector.module.css";

const OPTIONS: { value: RequestScope; label: string }[] = [
  { value: "corpus", label: "Team corpus" },
  { value: "mine", label: "My documents" },
];

/** Paths that show one object of one scope (a conversation, a trace, a page, an entity): left on a switch. */
const SCOPED_VIEW = /^\/(?:ask\/.+|inspector\/.+|pages\/.+|entities\/.+)$/;

export function ScopeSelector() {
  const { scope, setScope, store } = useScope();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  if (store?.enabled !== true) return null;
  const onChange = (next: RequestScope) => {
    if (next === scope) return;
    setScope(next);
    if (SCOPED_VIEW.test(pathname)) navigate("/ask");
  };
  return (
    <div className={styles.selector} data-scope={scope}>
      <Segmented<RequestScope>
        options={OPTIONS}
        value={scope}
        onChange={onChange}
        aria-label="Ask and browse"
        size="sm"
      />
    </div>
  );
}

/** A plain line naming the scope, for screens that act on one scope's items (Review, Tensions, an entity page). */
export function ScopeNote() {
  const { scope } = useScope();
  if (scope !== "mine") return null;
  return (
    <p className={styles.note} data-testid="scope-note">
      Showing <strong>My documents</strong>: only your own store. Switch to Team corpus for the
      shared knowledge base.
    </p>
  );
}

/** On a collapsed rail the selector is hidden, so in scope `mine` a small badge still says which store Ask reads
 * (session 142 E-UI review MINOR-3). The team corpus is the default and shows nothing. */
export function ScopeBadge() {
  const { scope } = useScope();
  if (scope !== "mine") return null;
  const label = "Asking and browsing: My documents. Expand the sidebar to switch.";
  return (
    <p className={styles.badge} data-testid="scope-badge" aria-label={label} title={label}>
      Mine
    </p>
  );
}
