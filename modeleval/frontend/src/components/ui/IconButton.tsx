import type { ButtonHTMLAttributes } from "react";

import type { ButtonSize, ButtonVariant } from "./Button";
import styles from "./Button.module.css";
import { Icon } from "./Icon";
import type { IconName } from "./Icon";

export interface IconButtonProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, "children"> {
  icon: IconName;
  /** Required: an icon-only control needs an accessible name (also the native tooltip). */
  label: string;
  variant?: ButtonVariant;
  size?: ButtonSize;
}

/** Square icon-only button. `label` becomes aria-label and title. */
export function IconButton({
  icon,
  label,
  variant = "ghost",
  size = "md",
  className,
  type = "button",
  ...rest
}: IconButtonProps) {
  const cls = [
    styles.btn,
    styles.icon,
    styles[variant],
    size !== "md" ? styles[size] : "",
    className,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <button type={type} className={cls} aria-label={label} title={label} {...rest}>
      <Icon name={icon} size={size === "sm" ? 16 : 18} />
    </button>
  );
}
