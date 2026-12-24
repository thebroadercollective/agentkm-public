import type { ReactNode } from "react";

import { Button } from "./Button";
import styles from "./FilterBar.module.css";

export interface FilterBarProps {
  children: ReactNode;
  onClear?: () => void;
}

/** Flex row of filter controls (Select, etc.) with an optional "Clear filters"
 * action — tensions dashboard / queues. */
export function FilterBar({ children, onClear }: FilterBarProps) {
  return (
    <div className={styles.bar}>
      {children}
      {onClear && (
        <Button variant="ghost" size="sm" className={styles.clear} onClick={onClear}>
          Clear filters
        </Button>
      )}
    </div>
  );
}
