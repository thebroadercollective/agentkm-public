// Inline SVG icon set (session 138 L-S). Drawn for this app on a 20x20 grid,
// 1.5px non-scaling stroke at any size, round caps, currentColor; no icon font or CDN (NFR-1).
import type { SVGProps } from "react";

export type IconName =
  | "ask"
  | "inspector"
  | "browse"
  | "review"
  | "tensions"
  | "admin"
  | "saved"
  | "recent"
  | "thread"
  | "chevron-down"
  | "chevron-right"
  | "chevron-left"
  | "rail-collapse"
  | "rail-expand"
  | "menu"
  | "close"
  | "sun"
  | "moon"
  | "system"
  | "sign-out"
  | "check"
  | "info"
  | "warning"
  | "error"
  | "copy"
  | "external"
  | "search"
  // kmeval additions (lane L5-ui)
  | "arrow-up"
  | "arrow-down"
  | "equal"
  | "play"
  | "pause"
  | "stop"
  | "plus"
  | "trash"
  | "compare"
  | "pack"
  | "runs";

const PATHS: Record<IconName, string[]> = {
  // speech bubble with a question tail
  ask: [
    "M4 4.5h12a1.5 1.5 0 0 1 1.5 1.5v7a1.5 1.5 0 0 1-1.5 1.5H9l-3.5 3v-3H4A1.5 1.5 0 0 1 2.5 13V6A1.5 1.5 0 0 1 4 4.5z",
    "M8.2 8a1.8 1.8 0 1 1 2.6 1.6c-.5.3-.8.6-.8 1.1",
    "M10 12.4v.1",
  ],
  // funnel
  inspector: ["M3 4h14l-5.2 6.2V16l-3.6-1.6v-4.2z"],
  // open book
  browse: [
    "M10 5.5C8.5 4.4 6.3 4 3 4v11c3.3 0 5.5.4 7 1.5",
    "M10 5.5C11.5 4.4 13.7 4 17 4v11c-3.3 0-5.5.4-7 1.5",
    "M10 5.5v11",
  ],
  // checklist
  review: [
    "M8.5 5.5H17",
    "M8.5 10H17",
    "M8.5 14.5H17",
    "M3 5.5l1.2 1.2L6.5 4.4",
    "M3 10l1.2 1.2L6.5 8.9",
    "M3.5 14.5h2",
  ],
  // two opposing arrows
  tensions: ["M3 7h12.5", "M12.5 4l3 3-3 3", "M17 13H4.5", "M7.5 10l-3 3 3 3"],
  // sliders
  admin: ["M4 3.5v13", "M10 3.5v13", "M16 3.5v13", "M2.5 12.5h3", "M8.5 7h3", "M14.5 11h3"],
  // bookmark
  saved: ["M5.5 3.5h9v13L10 13.2l-4.5 3.3z"],
  // clock
  recent: ["M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14z", "M10 6.5V10l2.5 1.6"],
  // single thread line
  thread: ["M5 6h10", "M5 10h7", "M5 14h4"],
  "chevron-down": ["M5.5 8l4.5 4.5L14.5 8"],
  "chevron-right": ["M8 5.5l4.5 4.5L8 14.5"],
  "chevron-left": ["M12 5.5L7.5 10l4.5 4.5"],
  "rail-collapse": ["M3.5 4h13v12h-13z", "M8 4v12", "M13.5 8l-2 2 2 2"],
  "rail-expand": ["M3.5 4h13v12h-13z", "M8 4v12", "M11.5 8l2 2-2 2"],
  menu: ["M3.5 6h13", "M3.5 10h13", "M3.5 14h13"],
  close: ["M5.5 5.5l9 9", "M14.5 5.5l-9 9"],
  sun: [
    "M10 6.8a3.2 3.2 0 1 0 0 6.4 3.2 3.2 0 0 0 0-6.4z",
    "M10 2.5v1.5",
    "M10 16v1.5",
    "M2.5 10H4",
    "M16 10h1.5",
    "M4.7 4.7l1 1",
    "M14.3 14.3l1 1",
    "M4.7 15.3l1-1",
    "M14.3 5.7l1-1",
  ],
  moon: ["M15.8 12.3A6.5 6.5 0 0 1 7.7 4.2a6.5 6.5 0 1 0 8.1 8.1z"],
  system: ["M3 4.5h14v9H3z", "M7.5 16.5h5", "M10 13.5v3"],
  "sign-out": ["M8 4H4.5v12H8", "M12 6.5L15.5 10 12 13.5", "M15.5 10H7.5"],
  check: ["M4.5 10.5l3.5 3.5 7.5-8"],
  info: ["M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14z", "M10 9v4.5", "M10 6.4v.1"],
  warning: ["M10 3.2l7.5 13H2.5z", "M10 8.5v3.5", "M10 14.2v.1"],
  error: ["M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14z", "M7.5 7.5l5 5", "M12.5 7.5l-5 5"],
  copy: ["M7 7h9v9.5H7z", "M13 7V3.5H4V13h3"],
  external: ["M11.5 3.5h5v5", "M16.5 3.5L9.5 10.5", "M14.5 11.5v5h-11v-11h5"],
  search: ["M8.8 3.5a5.3 5.3 0 1 0 0 10.6 5.3 5.3 0 0 0 0-10.6z", "M12.7 12.7l3.8 3.8"],
  // kmeval additions (lane L5-ui), same 20x20 grid and stroke
  "arrow-up": ["M10 16V4.5", "M5.5 9L10 4.5 14.5 9"],
  "arrow-down": ["M10 4v11.5", "M5.5 11l4.5 4.5 4.5-4.5"],
  equal: ["M4.5 8h11", "M4.5 12h11"],
  play: ["M6.5 4.5v11l9-5.5z"],
  pause: ["M7 4.5v11", "M13 4.5v11"],
  stop: ["M5.5 5.5h9v9h-9z"],
  plus: ["M10 4.5v11", "M4.5 10h11"],
  trash: ["M4 6h12", "M8 6V4h4v2", "M5.5 6l.8 10h7.4l.8-10"],
  // two offset bars
  compare: ["M3.5 15.5V9", "M8 15.5V4.5", "M12 15.5V7", "M16.5 15.5V11"],
  // stacked layers
  pack: ["M10 3l7 3.5-7 3.5-7-3.5z", "M3 10l7 3.5 7-3.5", "M3 13.5L10 17l7-3.5"],
  // list with progress
  runs: ["M3.5 5h13", "M3.5 10h8", "M3.5 15h11"],
};

export interface IconProps extends Omit<SVGProps<SVGSVGElement>, "name"> {
  name: IconName;
  /** Rendered size in px (square). Default 18. */
  size?: number;
  /** Accessible label; omit for decorative icons (aria-hidden). */
  title?: string;
}

export function Icon({ name, size = 18, title, ...rest }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden={title ? undefined : true}
      role={title ? "img" : undefined}
      focusable="false"
      {...rest}
    >
      {title && <title>{title}</title>}
      {PATHS[name].map((d) => (
        <path key={d} d={d} vectorEffect="non-scaling-stroke" />
      ))}
    </svg>
  );
}
