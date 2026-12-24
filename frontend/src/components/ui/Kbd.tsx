import type { ReactNode } from "react";

import styles from "./Kbd.module.css";

/** A key or key chord, e.g. <Kbd>Ctrl</Kbd> <Kbd>Enter</Kbd>. */
export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className={styles.kbd}>{children}</kbd>;
}
