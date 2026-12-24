// Rerank score distribution: every scored passage as one bar, in rank order, with the relevance
// floor tau drawn across and the keep_top cut drawn down. A trace where nothing cleared the floor
// (OI-791) reads at a glance: every bar sits under the line.
//
// The bars are an SVG stretched to the box (preserveAspectRatio="none", no text inside it); every
// label is HTML positioned in percent, so text never scales with the viewport.
import type { RerankPoint } from "./traceModel";
import { fmtScore } from "./traceModel";
import styles from "./ScoreChart.module.css";

export interface ScoreChartProps {
  points: RerankPoint[];
  tau: number;
  keepTop: number;
}

const H = 100;

export function ScoreChart({ points, tau, keepTop }: ScoreChartProps) {
  const n = points.length;
  if (n === 0) return <p className={styles.empty}>No passage was scored by the reranker.</p>;
  const w = n;
  const gap = n > 60 ? 0.18 : 0.28;
  const tauY = H * (1 - Math.min(1, Math.max(0, tau)));
  const cut = Math.min(keepTop, n);
  const showCut = keepTop > 0 && keepTop < n;
  const summary = `${n} passages scored; best ${fmtScore(points[0].score)}; floor ${fmtScore(tau, 2)}; ${
    points.filter((p) => p.score >= tau).length
  } at or above the floor`;

  return (
    <figure className={styles.figure}>
      <div className={styles.plot}>
        <div className={styles.yaxis} aria-hidden="true">
          <span style={{ top: "0%" }}>1.0</span>
          <span style={{ top: "50%" }}>0.5</span>
          <span style={{ top: "100%" }}>0</span>
        </div>
        <div className={styles.area}>
          <svg
            className={styles.svg}
            viewBox={`0 0 ${w} ${H}`}
            preserveAspectRatio="none"
            role="img"
            aria-label={summary}
          >
            <line className={styles.grid} x1={0} x2={w} y1={H / 2} y2={H / 2} />
            {points.map((p, i) => {
              const s = Math.min(1, Math.max(0, p.score));
              const h = Math.max(H * s, 0.8);
              return (
                <rect
                  key={p.chunkId}
                  className={styles[p.state]}
                  x={i + gap / 2}
                  y={H - h}
                  width={1 - gap}
                  height={h}
                >
                  <title>{`#${p.rank} · ${fmtScore(p.score, 4)}`}</title>
                </rect>
              );
            })}
            {showCut && <line className={styles.cut} x1={cut} x2={cut} y1={0} y2={H} />}
            <line className={styles.tau} x1={0} x2={w} y1={tauY} y2={tauY} />
          </svg>
          <span className={styles.tauLabel} style={{ top: `${tauY}%` }}>
            floor τ {fmtScore(tau, 2)}
          </span>
          {showCut && (
            <span
              className={styles.cutLabel}
              style={
                cut / n > 0.7
                  ? { right: `${(1 - cut / n) * 100}%`, textAlign: "right" }
                  : { left: `${(cut / n) * 100}%` }
              }
            >
              keep_top {keepTop}
            </span>
          )}
        </div>
      </div>
      <div className={styles.xaxis} aria-hidden="true">
        <span>rank 1</span>
        <span>rank {n}</span>
      </div>
    </figure>
  );
}
