// Small kmeval-specific display pieces built on the copied Apparatus kit.
import type { ReactNode } from "react";

import type { Lang, RunStatus, Severity } from "../api/types";
import { LANG_LABEL, LANG_NAME, SEVERITY_LABEL, STATUS_LABEL } from "../lib/format";
import type { RunLetter } from "../lib/compare";
import { Badge, Icon } from "./ui";
import type { BadgeTone, IconName } from "./ui";

/** A language key: fixed swatch + code. The swatch colour is the same in every view. */
export function LangTag({ lang, full = false }: { lang: Lang | "all"; full?: boolean }) {
  if (lang === "all") return <span className="lang-tag">{LANG_LABEL.all}</span>;
  return (
    <span className="lang-tag" title={LANG_NAME[lang]}>
      <span className={`swatch lang-${lang}`} aria-hidden="true" />
      {full ? LANG_NAME[lang] : LANG_LABEL[lang]}
    </span>
  );
}

/** A run key in a comparison: a filled letter chip in the run's fixed colour. */
export function RunTag({ letter, title }: { letter: RunLetter; title?: string }) {
  return (
    <span className={`run-tag run-${letter.toLowerCase()}`} title={title} aria-label={title ? `Run ${letter}: ${title}` : `Run ${letter}`}>
      {letter}
    </span>
  );
}

const SEV_TONE: Record<Severity, BadgeTone> = { critical: "error", major: "warn", minor: "neutral" };
const SEV_ICON: Record<Severity, IconName> = { critical: "error", major: "warning", minor: "info" };

export function SeverityBadge({ severity }: { severity: Severity }) {
  return (
    <Badge tone={SEV_TONE[severity]}>
      <Icon name={SEV_ICON[severity]} size={13} />
      {SEVERITY_LABEL[severity]}
    </Badge>
  );
}

const STATUS_TONE: Record<RunStatus, BadgeTone> = {
  queued: "neutral",
  running: "accent",
  paused: "warn",
  scoring: "accent",
  complete: "ok",
  failed: "error",
  cancelled: "neutral",
};
const STATUS_ICON: Partial<Record<RunStatus, IconName>> = {
  running: "play",
  scoring: "play",
  paused: "pause",
  complete: "check",
  failed: "error",
  cancelled: "stop",
};

export function StatusBadge({ status }: { status: RunStatus }) {
  const icon = STATUS_ICON[status];
  return (
    <Badge tone={STATUS_TONE[status]}>
      {icon && <Icon name={icon} size={12} />}
      {STATUS_LABEL[status]}
    </Badge>
  );
}

/**
 * A horizontal meter. `value / max` fills the track; an optional `plan` marker shows the planned
 * amount, and filling past it turns the overrun amber (with a text label, never colour alone).
 */
export function Meter({
  value,
  max,
  label,
  detail,
  over = false,
  tone = "accent",
}: {
  value: number;
  max: number;
  label: string;
  detail?: ReactNode;
  over?: boolean;
  tone?: "accent" | "muted";
}) {
  const pct = max > 0 ? Math.min(100, (value / max) * 100) : 0;
  return (
    <div className="meter">
      <div className="meter-head">
        <span className="meter-label">{label}</span>
        {detail && <span className="meter-detail">{detail}</span>}
      </div>
      <div
        className={`meter-track${over ? " over" : ""}${tone === "muted" ? " muted" : ""}`}
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={Math.min(value, max)}
      >
        <div className="meter-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

export function Section({
  title,
  description,
  actions,
  children,
  id,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  id?: string;
}) {
  return (
    <section className="section" aria-labelledby={id}>
      <div className="section-head">
        <div>
          <h2 className="section-title" id={id}>
            {title}
          </h2>
          {description && <p className="section-desc">{description}</p>}
        </div>
        {actions && <div className="section-actions">{actions}</div>}
      </div>
      {children}
    </section>
  );
}

/** Banner for a state the reader must not miss (disqualified, judge unreliable, refused). */
export function Banner({
  tone,
  title,
  children,
}: {
  tone: "error" | "warn" | "info";
  title: ReactNode;
  children?: ReactNode;
}) {
  const icon: IconName = tone === "error" ? "error" : tone === "warn" ? "warning" : "info";
  return (
    <div className={`banner banner-${tone}`} role={tone === "error" ? "alert" : "status"}>
      <Icon name={icon} size={18} className="banner-icon" />
      <div>
        <p className="banner-title">{title}</p>
        {children && <div className="banner-body">{children}</div>}
      </div>
    </div>
  );
}
