import styles from "./Spinner.module.css";

export interface SpinnerProps {
  label?: string;
  size?: "sm" | "md";
}

/** Every view's loading placeholder. `prefers-reduced-motion` disables the
 * spin animation globally (index.css); the label still communicates state. */
export function Spinner({ label = "Loading", size = "md" }: SpinnerProps) {
  return (
    <span
      role="status"
      aria-label={label}
      className={[styles.spinner, size === "sm" ? styles.sm : ""].filter(Boolean).join(" ")}
    />
  );
}
