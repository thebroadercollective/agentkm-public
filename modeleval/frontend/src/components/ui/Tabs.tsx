import styles from "./Tabs.module.css";

export interface TabItem {
  id: string;
  label: string;
}

export interface TabsProps {
  tabs: TabItem[];
  activeId: string;
  onChange: (id: string) => void;
  "aria-label"?: string;
}

/**
 * Headless-ish tab strip: renders the `role="tablist"` control only — the
 * consumer (Admin.tsx tab shell) owns which panel is shown for `activeId`,
 * per the WAI-ARIA tabs pattern (arrow-key roving focus, wraps at the ends).
 */
export function Tabs({ tabs, activeId, onChange, "aria-label": ariaLabel }: TabsProps) {
  const move = (from: number, delta: number) => {
    const next = (from + delta + tabs.length) % tabs.length;
    onChange(tabs[next].id);
  };

  return (
    <div className={styles.tablist} role="tablist" aria-label={ariaLabel}>
      {tabs.map((tab, i) => {
        const active = tab.id === activeId;
        return (
          <button
            key={tab.id}
            type="button"
            role="tab"
            id={`tab-${tab.id}`}
            aria-selected={active}
            aria-controls={`tabpanel-${tab.id}`}
            tabIndex={active ? 0 : -1}
            className={[styles.tab, active ? styles.active : ""].filter(Boolean).join(" ")}
            onClick={() => onChange(tab.id)}
            onKeyDown={(e) => {
              if (e.key === "ArrowRight") {
                e.preventDefault();
                move(i, 1);
              } else if (e.key === "ArrowLeft") {
                e.preventDefault();
                move(i, -1);
              } else if (e.key === "Home") {
                e.preventDefault();
                onChange(tabs[0].id);
              } else if (e.key === "End") {
                e.preventDefault();
                onChange(tabs[tabs.length - 1].id);
              }
            }}
          >
            {tab.label}
          </button>
        );
      })}
    </div>
  );
}
