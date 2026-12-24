// Co-located inline-SVG chart for the Eval tab (Wave 6a Task B7). A horizontal
// bar per evaluated gate: the measured value fills toward a shared domain max,
// with a tick marking the gate's threshold. Passing bars use the ok token,
// failing bars the error token — the same pass/fail language as the gate table.
// Hand-rolled SVG only (NFR-1: no chart library / CDN / font).
import styles from "./GateBars.module.css";

export interface GateBar {
  label: string;
  measured: number;
  threshold: number;
  passing: boolean;
}

export interface GateBarsProps {
  gates: GateBar[];
  title: string;
}

const W = 720;
const ROW_H = 30;
const PAD = { top: 8, right: 56, bottom: 8, left: 168 };
const TRACK_W = W - PAD.left - PAD.right;

/** Format a value compactly: ints as-is, else 2 dp without trailing zeros. */
function fmt(v: number): string {
  return Number.isInteger(v) ? String(v) : Number(v.toFixed(2)).toString();
}

export function GateBars({ gates, title }: GateBarsProps) {
  const domainMax = Math.max(1, ...gates.map((g) => Math.max(g.measured, g.threshold)));
  const H = PAD.top + PAD.bottom + gates.length * ROW_H;
  const xFor = (v: number) => PAD.left + (Math.min(v, domainMax) / domainMax) * TRACK_W;

  return (
    <svg
      className={styles.svg}
      viewBox={`0 0 ${W} ${H}`}
      role="img"
      aria-label={title}
      preserveAspectRatio="xMidYMid meet"
    >
      <title>{title}</title>
      {gates.map((g, i) => {
        const y = PAD.top + i * ROW_H;
        const mid = y + ROW_H / 2;
        const barH = 12;
        const barY = mid - barH / 2;
        return (
          <g key={`${g.label}-${i}`} data-gate={g.label}>
            {/* label */}
            <text x={PAD.left - 12} y={mid + 4} textAnchor="end" className={styles.label}>
              {g.label}
            </text>
            {/* track */}
            <rect
              x={PAD.left}
              y={barY}
              width={TRACK_W}
              height={barH}
              rx={3}
              className={styles.track}
            />
            {/* measured fill */}
            <rect
              x={PAD.left}
              y={barY}
              width={Math.max(0, xFor(g.measured) - PAD.left)}
              height={barH}
              rx={3}
              className={g.passing ? styles.pass : styles.fail}
              data-passing={g.passing}
            >
              <title>{`${g.label}: measured ${fmt(g.measured)} vs threshold ${fmt(
                g.threshold,
              )}`}</title>
            </rect>
            {/* threshold tick */}
            <line
              x1={xFor(g.threshold)}
              x2={xFor(g.threshold)}
              y1={barY - 4}
              y2={barY + barH + 4}
              className={styles.threshold}
            />
            {/* measured value */}
            <text x={W - PAD.right + 8} y={mid + 4} textAnchor="start" className={styles.value}>
              {fmt(g.measured)}
            </text>
          </g>
        );
      })}
    </svg>
  );
}
