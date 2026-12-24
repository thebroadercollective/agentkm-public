// Co-located inline-SVG chart for the Ingest Trends tab (Wave 6a Task B7).
// A stacked weekly bar chart of documents processed, one segment per
// source_type×language stratum. Hand-rolled SVG only — NO external chart
// library, CDN, or font (NFR-1 / Global constraint 5). All colors come from
// CSS custom properties defined on the parent view so the chart re-themes with
// the app (light/dark). The domain is computed from the data; an empty series
// is the caller's concern (it renders an EmptyState instead of this).
import styles from "./TrendChart.module.css";

export interface TrendSeries {
  key: string;
  label: string;
  /** A CSS color (typically a `var(--series-n)` token) for this stratum. */
  color: string;
}

export interface TrendChartProps {
  /** Ordered week labels (ISO dates), oldest→newest — the x axis. */
  weeks: string[];
  series: TrendSeries[];
  /** values[weekIndex][seriesIndex] = docs processed. Rectangular. */
  values: number[][];
  /** Accessible summary; also the visually-hidden <title>. */
  title: string;
}

// Fixed viewBox — the SVG scales to its container via width:100%.
const W = 720;
const H = 240;
const PAD = { top: 16, right: 12, bottom: 40, left: 44 };
const PLOT_W = W - PAD.left - PAD.right;
const PLOT_H = H - PAD.top - PAD.bottom;

/** ISO date → short "M/D" tick label (locality: no Intl locale dependency). */
function weekTick(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.getUTCMonth() + 1}/${d.getUTCDate()}`;
}

/** A "nice" axis ceiling at or above `max` (1/2/5 × 10ⁿ), min 1. */
function niceCeil(max: number): number {
  if (max <= 0) return 1;
  const pow = Math.pow(10, Math.floor(Math.log10(max)));
  for (const step of [1, 2, 5, 10]) {
    if (max <= step * pow) return step * pow;
  }
  return 10 * pow;
}

export function TrendChart({ weeks, series, values, title }: TrendChartProps) {
  const totals = weeks.map((_, wi) =>
    series.reduce((sum, _s, si) => sum + (values[wi]?.[si] ?? 0), 0),
  );
  const domainMax = niceCeil(Math.max(1, ...totals));

  const n = weeks.length;
  const bandGap = 0.28; // fraction of a band left as gap
  const band = PLOT_W / Math.max(1, n);
  const barW = band * (1 - bandGap);
  const yFor = (v: number) => PAD.top + PLOT_H - (v / domainMax) * PLOT_H;
  const gridVals = [0, domainMax / 2, domainMax];

  return (
    <div className={styles.wrap}>
      <svg
        className={styles.svg}
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={title}
        preserveAspectRatio="xMidYMid meet"
      >
        <title>{title}</title>

        {/* Y gridlines + labels */}
        {gridVals.map((gv) => (
          <g key={gv}>
            <line
              x1={PAD.left}
              x2={PAD.left + PLOT_W}
              y1={yFor(gv)}
              y2={yFor(gv)}
              className={styles.grid}
            />
            <text x={PAD.left - 8} y={yFor(gv) + 4} textAnchor="end" className={styles.axisLabel}>
              {Math.round(gv)}
            </text>
          </g>
        ))}

        {/* Stacked bars */}
        {weeks.map((wk, wi) => {
          const x = PAD.left + wi * band + (band - barW) / 2;
          let cursor = PAD.top + PLOT_H; // baseline, stack upward
          return (
            <g key={wk}>
              {series.map((s, si) => {
                const v = values[wi]?.[si] ?? 0;
                if (v <= 0) return null;
                const h = (v / domainMax) * PLOT_H;
                cursor -= h;
                return (
                  <rect
                    key={s.key}
                    x={x}
                    y={cursor}
                    width={barW}
                    height={h}
                    fill={s.color}
                    className={styles.bar}
                    data-series={s.key}
                  >
                    <title>{`${s.label} · ${weekTick(wk)}: ${v}`}</title>
                  </rect>
                );
              })}
              <text
                x={x + barW / 2}
                y={H - PAD.bottom + 16}
                textAnchor="middle"
                className={styles.axisLabel}
              >
                {weekTick(wk)}
              </text>
            </g>
          );
        })}

        {/* Baseline axis */}
        <line
          x1={PAD.left}
          x2={PAD.left + PLOT_W}
          y1={PAD.top + PLOT_H}
          y2={PAD.top + PLOT_H}
          className={styles.axis}
        />
      </svg>

      <ul className={styles.legend}>
        {series.map((s) => (
          <li key={s.key} className={styles.legendItem}>
            <span className={styles.swatch} style={{ background: s.color }} aria-hidden="true" />
            {s.label}
          </li>
        ))}
      </ul>
    </div>
  );
}
