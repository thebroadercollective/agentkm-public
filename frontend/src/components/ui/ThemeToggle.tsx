import { useThemePreference } from "../../theme";
import type { ThemePreference } from "../../theme";
import { Button } from "./Button";
import { Icon } from "./Icon";
import type { IconName } from "./Icon";
import styles from "./ThemeToggle.module.css";

const ORDER: ThemePreference[] = ["system", "light", "dark"];
const ICON: Record<ThemePreference, IconName> = { system: "system", light: "sun", dark: "moon" };
const LABEL: Record<ThemePreference, string> = { system: "System", light: "Light", dark: "Dark" };

export interface ThemeToggleProps {
  /** Icon only (the collapsed rail). The accessible name is unchanged. */
  compact?: boolean;
  className?: string;
}

/**
 * Theme toggle: cycles System -> Light -> Dark -> System. "System" follows
 * prefers-color-scheme; Light/Dark write `<html data-theme>` (theme.ts).
 */
export function ThemeToggle({ compact = false, className }: ThemeToggleProps) {
  const [pref, setPref] = useThemePreference();
  const next = () => setPref(ORDER[(ORDER.indexOf(pref) + 1) % ORDER.length]);
  const label = `Theme: ${LABEL[pref]}. Click to change.`;

  return (
    <Button
      variant="ghost"
      size="sm"
      className={[styles.toggle, compact ? styles.compact : "", className]
        .filter(Boolean)
        .join(" ")}
      onClick={next}
      aria-label={label}
      title={label}
    >
      <Icon name={ICON[pref]} size={16} />
      {!compact && <span>{LABEL[pref]}</span>}
    </Button>
  );
}
