// App shell (session 138 L-S): a left rail (232px open, collapsible to an icon
// rail, an overlay drawer under 900px) + the content area. Role gating is
// computed by App.tsx and passed in unchanged.
import { type KeyboardEvent as ReactKeyboardEvent, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Link, NavLink, useLocation, useNavigate } from "react-router-dom";

import { logout } from "../../api/client";
import type { UserCtx } from "../../api/types";
import { ScopeBadge, ScopeSelector } from "../scope/ScopeSelector";
import { useScope } from "../scope/ScopeContext";
import { StatusLine } from "../ui";
import { Icon } from "../ui/Icon";
import type { IconName } from "../ui/Icon";
import { IconButton } from "../ui/IconButton";
import { ThemeToggle } from "../ui/ThemeToggle";
import styles from "./AppShell.module.css";
import { ConversationList } from "./ConversationList";
import { useConversationsLever } from "./lever";
import { type ConversationFilter, useConversations } from "./useConversations";
import type { ThreadItem } from "./useThreads";
import { useThreads } from "./useThreads";

const DRAWER_FOCUSABLE =
  'a[href], button:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

const RAIL_KEY = "km-rail";
const LISTS_KEY = "km-rail-lists";
const NARROW_QUERY = "(max-width: 899px)";

function readStored(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStored(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Non-fatal: the in-memory state still applies.
  }
}

interface ListState {
  saved: boolean;
  recent: boolean;
}

function readLists(): ListState {
  try {
    const v = JSON.parse(readStored(LISTS_KEY) ?? "{}") as Partial<ListState>;
    return { saved: v.saved !== false, recent: v.recent !== false };
  } catch {
    return { saved: true, recent: true };
  }
}

/** Session 141: the Conversations section's open state, under its own key (today's LISTS_KEY is unchanged). */
const CONV_LIST_KEY = "km-rail-conversations";

function useNarrow(): boolean {
  const get = () =>
    typeof window !== "undefined" && typeof window.matchMedia === "function"
      ? window.matchMedia(NARROW_QUERY).matches
      : false;
  const [narrow, setNarrow] = useState(get);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia(NARROW_QUERY);
    const on = () => setNarrow(mq.matches);
    mq.addEventListener?.("change", on);
    return () => mq.removeEventListener?.("change", on);
  }, []);
  return narrow;
}

interface NavItemProps {
  to: string;
  icon: IconName;
  label: string;
  collapsed: boolean;
  /** Extra path prefixes that also mark this item active. */
  also?: string[];
}

function NavItem({ to, icon, label, collapsed, also = [] }: NavItemProps) {
  const { pathname } = useLocation();
  const extraActive = also.some((p) => pathname.startsWith(p));
  return (
    <NavLink
      to={to}
      title={collapsed ? label : undefined}
      className={({ isActive }) =>
        [styles.navItem, isActive || extraActive ? styles.active : ""].filter(Boolean).join(" ")
      }
    >
      <Icon name={icon} size={18} />
      <span className={collapsed ? "visually-hidden" : styles.navLabel}>{label}</span>
    </NavLink>
  );
}

interface ThreadListProps {
  id: string;
  label: string;
  icon: IconName;
  items: ThreadItem[];
  emptyText: string;
  open: boolean;
  onToggle: () => void;
}

function ThreadList({ id, label, icon, items, emptyText, open, onToggle }: ThreadListProps) {
  const { pathname } = useLocation();
  const listId = `rail-${id}`;
  return (
    <div className={styles.threads}>
      <button
        type="button"
        className={styles.threadsToggle}
        aria-expanded={open}
        aria-controls={listId}
        onClick={onToggle}
      >
        <Icon name={open ? "chevron-down" : "chevron-right"} size={14} />
        <Icon name={icon} size={15} />
        <span>{label}</span>
        {items.length > 0 && <span className={styles.count}>{items.length}</span>}
      </button>
      {open && (
        <ul id={listId} className={styles.threadList} aria-label={label}>
          {items.length === 0 && <li className={styles.threadEmpty}>{emptyText}</li>}
          {items.map((t) => {
            const to = `/ask/${encodeURIComponent(t.traceId)}`;
            const active = pathname === to;
            return (
              <li key={t.traceId}>
                <Link
                  to={to}
                  className={[styles.thread, active ? styles.threadActive : ""]
                    .filter(Boolean)
                    .join(" ")}
                  aria-current={active ? "page" : undefined}
                  title={t.title}
                >
                  {t.title}
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export interface AppShellProps {
  user: UserCtx | null;
  isReviewer: boolean;
  isAdmin: boolean;
  children: ReactNode;
}

export function AppShell({ user, isReviewer, isAdmin, children }: AppShellProps) {
  const location = useLocation();
  const navigate = useNavigate();
  const narrow = useNarrow();
  const [collapsed, setCollapsed] = useState(() => readStored(RAIL_KEY) === "collapsed");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [lists, setLists] = useState<ListState>(readLists);
  // Session 141: with `[conversation].enabled` on, the Conversations list replaces Saved + Recent (DESIGN §4.4);
  // off, unknown or failed, the rail is today's.
  const conversationsOn = useConversationsLever(user !== null) === true;
  const { saved, recent } = useThreads(user !== null && !conversationsOn, location.pathname);
  const [convFilter, setConvFilter] = useState<ConversationFilter>("all");
  const [convOpen, setConvOpen] = useState(() => readStored(CONV_LIST_KEY) !== "closed");
  const conversations = useConversations(
    user !== null && conversationsOn,
    convFilter,
    location.pathname,
  );
  const navRef = useRef<HTMLElement | null>(null);
  const drawerActive = narrow && drawerOpen;
  // PUS (session 142 lane E-UI): the scope selector, the My documents entry (a store that exists, frozen included)
  // and the scope-refusal message (PUS-P5-X4).
  const { store, refusal, clearRefusal } = useScope();
  const hasStore = store !== null && (store.enabled || store.frozen);

  // Review m3 (session 138 lane L-FIX): the mobile drawer is modal for focus — focus moves into it on open, Tab
  // stays inside it, and focus returns to the opener (the hamburger) on close.
  useEffect(() => {
    if (!drawerActive) return;
    const opener = document.activeElement as HTMLElement | null;
    const first = navRef.current?.querySelector<HTMLElement>(DRAWER_FOCUSABLE);
    first?.focus();
    return () => {
      if (opener && typeof opener.focus === "function" && document.contains(opener)) opener.focus();
    };
  }, [drawerActive]);

  const onDrawerKey = (e: ReactKeyboardEvent<HTMLElement>) => {
    if (!drawerActive || e.key !== "Tab") return;
    const items = Array.from(navRef.current?.querySelectorAll<HTMLElement>(DRAWER_FOCUSABLE) ?? []);
    if (items.length === 0) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  };

  // Close the drawer on navigation.
  useEffect(() => {
    setDrawerOpen(false);
  }, [location.pathname]);

  // Escape closes the drawer.
  useEffect(() => {
    if (!drawerOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setDrawerOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [drawerOpen]);

  const railCollapsed = !narrow && collapsed;

  const toggleCollapsed = () => {
    const next = !collapsed;
    setCollapsed(next);
    writeStored(RAIL_KEY, next ? "collapsed" : "open");
  };

  const toggleList = (which: keyof ListState) => {
    const next = { ...lists, [which]: !lists[which] };
    setLists(next);
    writeStored(LISTS_KEY, JSON.stringify(next));
  };

  const onSignOut = async () => {
    try {
      await logout();
    } catch {
      // Already signed out or the server is unreachable: go to login anyway.
    }
    navigate("/login");
  };

  const railClass = [
    styles.rail,
    railCollapsed ? styles.collapsed : "",
    narrow ? styles.drawer : "",
    narrow && drawerOpen ? styles.drawerOpen : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div className={[styles.shell, railCollapsed ? styles.shellCollapsed : ""].join(" ")}>
      {narrow && (
        <header className={styles.topbar}>
          <IconButton
            icon="menu"
            label="Open navigation"
            aria-expanded={drawerOpen}
            aria-controls="app-rail"
            onClick={() => setDrawerOpen(true)}
          />
          <Link to="/ask" className={styles.brandLink}>
            AgentKM
          </Link>
        </header>
      )}
      {narrow && drawerOpen && (
        <div
          className={styles.scrim}
          data-testid="rail-scrim"
          onClick={() => setDrawerOpen(false)}
        />
      )}
      <nav
        id="app-rail"
        ref={navRef}
        className={railClass}
        aria-label="Main"
        onKeyDown={onDrawerKey}
      >
        <div className={styles.railHead}>
          {!railCollapsed && (
            <Link to="/ask" className={styles.brandLink}>
              AgentKM
            </Link>
          )}
          {narrow ? (
            <IconButton
              icon="close"
              label="Close navigation"
              onClick={() => setDrawerOpen(false)}
            />
          ) : (
            <IconButton
              icon={railCollapsed ? "rail-expand" : "rail-collapse"}
              label={railCollapsed ? "Expand sidebar" : "Collapse sidebar"}
              aria-expanded={!railCollapsed}
              onClick={toggleCollapsed}
            />
          )}
        </div>

        {!railCollapsed && user && <ScopeSelector />}
        {railCollapsed && user && <ScopeBadge />}

        <div className={styles.railBody}>
          <div className={styles.group}>
            <NavItem to="/ask" icon="ask" label="Ask" collapsed={railCollapsed} />
            {!railCollapsed && user && conversationsOn && (
              <div className={styles.askLists}>
                <ConversationList
                  items={conversations.items}
                  filter={convFilter}
                  onFilter={setConvFilter}
                  onUpdate={conversations.update}
                  open={convOpen}
                  onToggle={() => {
                    writeStored(CONV_LIST_KEY, convOpen ? "closed" : "open");
                    setConvOpen(!convOpen);
                  }}
                />
              </div>
            )}
            {!railCollapsed && user && !conversationsOn && (
              <div className={styles.askLists}>
                <ThreadList
                  id="saved"
                  label="Saved"
                  icon="saved"
                  items={saved}
                  emptyText="Saved answers appear here."
                  open={lists.saved}
                  onToggle={() => toggleList("saved")}
                />
                <ThreadList
                  id="recent"
                  label="Recent"
                  icon="recent"
                  items={recent}
                  emptyText="Your questions appear here."
                  open={lists.recent}
                  onToggle={() => toggleList("recent")}
                />
              </div>
            )}
            <NavItem to="/inspector" icon="inspector" label="Inspector" collapsed={railCollapsed} />
            {/* Browse/Pages are [user] (entities.py): any authenticated user. */}
            <NavItem
              to="/browse"
              icon="browse"
              label="Browse"
              collapsed={railCollapsed}
              also={["/pages/", "/entities/"]}
            />
            {user && hasStore && (
              <NavItem
                to="/my-documents"
                icon="saved"
                label="My documents"
                collapsed={railCollapsed}
              />
            )}
          </div>
          {isReviewer && (
            <div className={styles.group}>
              <NavItem to="/review" icon="review" label="Review" collapsed={railCollapsed} />
              <NavItem to="/tensions" icon="tensions" label="Tensions" collapsed={railCollapsed} />
            </div>
          )}
          {isAdmin && (
            <div className={styles.group}>
              <NavItem to="/admin" icon="admin" label="Admin" collapsed={railCollapsed} />
            </div>
          )}
        </div>

        <div className={styles.railFoot}>
          {user ? (
            <span className={styles.user} title={user.display}>
              <span className={styles.avatar} aria-hidden="true">
                {user.display.trim().charAt(0).toUpperCase() || "?"}
              </span>
              <span className={railCollapsed ? "visually-hidden" : styles.userName}>
                {user.display}
              </span>
            </span>
          ) : (
            !railCollapsed && (
              <Link to="/login" className={styles.signIn}>
                Sign in
              </Link>
            )
          )}
          <div className={styles.footActions}>
            <ThemeToggle compact />
            {user && <IconButton icon="sign-out" label="Sign out" size="sm" onClick={onSignOut} />}
          </div>
        </div>
      </nav>
      <main className={styles.content} id="main">
        {refusal && (
          <div className={styles.scopeRefusal} data-testid="scope-refusal">
            <StatusLine tone="warn">{refusal}</StatusLine>
            <IconButton icon="close" label="Dismiss" size="sm" onClick={clearRefusal} />
          </div>
        )}
        {children}
      </main>
    </div>
  );
}
