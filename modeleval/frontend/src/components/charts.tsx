// Charts. Plain SVG (no chart library): every mark has a hover/focus tooltip and a text label, the
// language and run colours come from tokens.css, and every chart sits next to a table holding the
// same numbers (dataviz skill: identity never by colour alone, a table view always exists).
import { useState } from "react";
import type { ReactNode } from "react";

import type { Fmt, Lang, VerdictKind } from "../api/types";
import { fmtCI, fmtDelta, fmtMagnitude, fmtValue, LANG_LABEL } from "../lib/format";
import type { RunLetter } from "../lib/compare";

interface Tip {
  x: number;
  y: number;
  content: ReactNode;
}

function useTip() {
  const [tip, setTip] = useState<Tip | null>(null);
  return { tip, setTip };
}

function TipBox({ tip }: { tip: Tip | null }) {
  if (!tip) return null;
  return (
    <div className="chart-tip" role="tooltip" style={{ left: tip.x, top: tip.y }}>
      {tip.content}
    </div>
  );
}

function niceMax(v: number, fmt: Fmt): number {
  if (fmt === "pct" || fmt === "ratio") return Math.min(1, Math.ceil((v * 1.08) * 10) / 10);
  if (fmt === "score100") return Math.min(100, Math.ceil((v * 1.08) / 10) * 10);
  const p = 10 ** Math.floor(Math.log10(Math.max(v, 1e-9)));
  return Math.ceil((v * 1.08) / p) * p;
}

export interface BarDatum {
  key: string;
  label: string; // text label under / beside the bar
  value: number | null;
  lo?: number | null;
  hi?: number | null;
  colorVar: string; // e.g. "--lang-en"
  tip?: ReactNode;
}

/**
 * Vertical bars with CI whiskers. `groups` produces grouped bars (one group per language, one bar
 * per run); a single group draws one bar per datum.
 */
export function BarChart({
  groups,
  fmt,
  height = 160,
  ariaLabel,
  minZero = true,
}: {
  groups: { key: string; label: ReactNode; bars: BarDatum[] }[];
  fmt: Fmt;
  height?: number;
  ariaLabel: string;
  minZero?: boolean;
}) {
  const { tip, setTip } = useTip();
  const all = groups.flatMap((g) => g.bars);
  const vals = all.flatMap((b) => [b.value ?? 0, b.hi ?? b.value ?? 0, b.lo ?? b.value ?? 0]);
  const lo = minZero ? Math.min(0, ...vals) : Math.min(...vals);
  // Every value <= 0 (an all-negative utility): the top of the axis is zero, not 1e-9.
  const vmax = Math.max(...vals);
  const hi = vmax > 0 ? niceMax(vmax, fmt) : vmax < 0 || lo < 0 ? 0 : niceMax(1e-9, fmt);
  const W = 100; // percent-based x, fixed px y
  const padTop = 8;
  const padBottom = 2;
  const plotH = height - padTop - padBottom;
  const y = (v: number) => padTop + plotH * (1 - (v - lo) / (hi - lo || 1));
  const nGroups = groups.length;
  const gw = W / nGroups;
  const ticks = [lo, (lo + hi) / 2, hi];

  return (
    <div className="chart" onMouseLeave={() => setTip(null)}>
      <div className="chart-plot">
        <div className="chart-yaxis" aria-hidden="true" style={{ height }}>
          {ticks.map((t) => (
            <span key={t} style={{ top: y(t) }}>
              {fmtValue(fmt, t)}
            </span>
          ))}
        </div>
        <svg className="chart-svg" width="100%" height={height} viewBox={`0 0 ${W} ${height}`} preserveAspectRatio="none" role="img" aria-label={ariaLabel}>
          {ticks.map((t) => (
            <line key={t} x1={0} x2={W} y1={y(t)} y2={y(t)} className="grid-line" vectorEffect="non-scaling-stroke" />
          ))}
          {groups.map((g, gi) => {
            const n = g.bars.length;
            const inner = gw * 0.72;
            const gap = n > 1 ? inner * 0.06 : 0;
            const bw = (inner - gap * (n - 1)) / n;
            const x0 = gi * gw + (gw - inner) / 2;
            return g.bars.map((b, bi) => {
              if (b.value === null) return null;
              const x = x0 + bi * (bw + gap);
              // Bars grow from the zero line both ways (a negative utility draws downwards, UI review M1).
              const y0 = y(Math.min(Math.max(0, lo), hi));
              const yv = y(b.value);
              const h = Math.max(0.5, Math.abs(y0 - yv));
              const cx = x + bw / 2;
              const show = (e: React.MouseEvent | React.FocusEvent) => {
                const host = (e.currentTarget as Element).closest(".chart")!.getBoundingClientRect();
                const r = (e.currentTarget as Element).getBoundingClientRect();
                setTip({
                  x: r.left - host.left + r.width / 2,
                  y: r.top - host.top,
                  content: b.tip ?? (
                    <>
                      <strong>{b.label}</strong> {fmtValue(fmt, b.value)} {fmtCI(fmt, b.lo, b.hi)}
                    </>
                  ),
                });
              };
              return (
                <g key={`${g.key}-${b.key}`}>
                  <rect x={x} y={Math.min(y0, yv)} width={bw} height={h} rx={0.6} style={{ fill: `var(${b.colorVar})` }} className="bar" />
                  {b.lo != null && b.hi != null && (
                    <g className="whisker">
                      <line x1={cx} x2={cx} y1={y(b.hi)} y2={y(b.lo)} vectorEffect="non-scaling-stroke" />
                      <line x1={cx - bw * 0.22} x2={cx + bw * 0.22} y1={y(b.hi)} y2={y(b.hi)} vectorEffect="non-scaling-stroke" />
                      <line x1={cx - bw * 0.22} x2={cx + bw * 0.22} y1={y(b.lo)} y2={y(b.lo)} vectorEffect="non-scaling-stroke" />
                    </g>
                  )}
                  {/* hit target larger than the mark */}
                  <rect
                    x={x - gap / 2}
                    y={padTop}
                    width={bw + gap}
                    height={plotH}
                    className="hit"
                    tabIndex={0}
                    aria-label={`${b.label}: ${fmtValue(fmt, b.value)} ${fmtCI(fmt, b.lo, b.hi)}`}
                    onMouseEnter={show}
                    onFocus={show}
                    onBlur={() => setTip(null)}
                  />
                </g>
              );
            });
          })}
        </svg>
        <TipBox tip={tip} />
      </div>
      <div className="chart-xaxis" aria-hidden="true">
        {groups.map((g) => (
          <span key={g.key} style={{ width: `${100 / nGroups}%` }}>
            {g.label}
          </span>
        ))}
      </div>
    </div>
  );
}

/** Per-language bars of one metric (colours = the fixed language series). */
export function LanguageBars({
  cells,
  fmt,
  label,
  height = 120,
}: {
  cells: Partial<Record<Lang, { value: number | null; ci_lo: number | null; ci_hi: number | null; n?: number }>>;
  fmt: Fmt;
  label: string;
  height?: number;
}) {
  const langs: Lang[] = ["en", "ru", "zh"];
  return (
    <BarChart
      ariaLabel={`${label} by language`}
      fmt={fmt}
      height={height}
      groups={langs.map((l) => ({
        key: l,
        label: LANG_LABEL[l],
        bars: [
          {
            key: l,
            label: LANG_LABEL[l],
            value: cells[l]?.value ?? null,
            lo: cells[l]?.ci_lo,
            hi: cells[l]?.ci_hi,
            colorVar: `--lang-${l}`,
          },
        ],
      }))}
    />
  );
}

/**
 * The verdict instrument: the difference (candidate − reference) on an axis centred at zero, with
 * its 95% CI, the noise-floor band (differences inside it are indistinguishable from replicate
 * noise) and the MDD ticks (the smallest difference this pack can detect).
 */
export function DeltaGauge({
  delta,
  lo,
  hi,
  noiseFloor,
  provisional,
  mdd,
  fmt,
  verdict,
  letter,
  refLetter,
}: {
  delta: number;
  lo: number;
  hi: number;
  noiseFloor: number | null;
  provisional?: boolean;
  mdd: number | null;
  fmt: Fmt;
  verdict: VerdictKind;
  letter: RunLetter;
  refLetter: RunLetter;
}) {
  const span = Math.max(Math.abs(lo), Math.abs(hi), noiseFloor ?? 0, mdd ?? 0) * 1.25 || 1;
  const W = 600;
  const H = 48;
  const x = (v: number) => W / 2 + (v / span) * (W / 2 - 12);
  const cy = 24;
  const deltaFmt: Fmt = fmt === "pct" ? "pct" : fmt;
  return (
    <figure className={`gauge gauge-${verdict}`}>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" height={H} role="img" aria-label={`Difference ${letter} minus ${refLetter}: ${fmtDelta(deltaFmt, delta)}, 95% interval ${fmtDelta(deltaFmt, lo)} to ${fmtDelta(deltaFmt, hi)}${noiseFloor != null ? `, noise floor ${fmtMagnitude(fmt, noiseFloor)}${provisional ? " (provisional)" : ""}` : ""}${mdd != null ? `, MDD ${fmtMagnitude(fmt, mdd)}` : ""}.`}>
        {noiseFloor != null && noiseFloor > 0 && (
          <rect x={x(-noiseFloor)} y={cy - 14} width={x(noiseFloor) - x(-noiseFloor)} height={28} className="gauge-noise" rx={3} />
        )}
        <line x1={8} x2={W - 8} y1={cy} y2={cy} className="gauge-axis" />
        <line x1={x(0)} x2={x(0)} y1={cy - 18} y2={cy + 18} className="gauge-zero" />
        {mdd != null &&
          [-mdd, mdd].map((m) => <line key={m} x1={x(m)} x2={x(m)} y1={cy - 10} y2={cy + 10} className="gauge-mdd" />)}
        <line x1={x(lo)} x2={x(hi)} y1={cy} y2={cy} className="gauge-ci" />
        <line x1={x(lo)} x2={x(lo)} y1={cy - 7} y2={cy + 7} className="gauge-ci" />
        <line x1={x(hi)} x2={x(hi)} y1={cy - 7} y2={cy + 7} className="gauge-ci" />
        <circle cx={x(delta)} cy={cy} r={6.5} className="gauge-dot" />
      </svg>
      <div className="gauge-ends" aria-hidden="true">
        <span>{refLetter} better</span>
        <span>0</span>
        <span>{letter} better</span>
      </div>
      <figcaption className="gauge-key">
        <span className="key-item">
          <span className="key-dot" aria-hidden="true" /> Difference {fmtDelta(deltaFmt, delta)}, 95% interval {fmtDelta(deltaFmt, lo)} to {fmtDelta(deltaFmt, hi)}
        </span>
        {noiseFloor != null && (
          <span className="key-item">
            <span className="key-band" aria-hidden="true" /> Noise floor ±{fmtMagnitude(fmt, noiseFloor)}
            {provisional ? " (provisional)" : ""}
          </span>
        )}
        {mdd != null && (
          <span className="key-item">
            <span className="key-tick" aria-hidden="true" /> Smallest detectable difference ±{fmtMagnitude(fmt, mdd)}
          </span>
        )}
      </figcaption>
    </figure>
  );
}

/** Tiny horizontal rate bars per language (issue rates). */
export function RateBars({ rates }: { rates: Partial<Record<Lang | "all", number>> }) {
  const langs: Lang[] = ["en", "ru", "zh"];
  const max = Math.max(0.0001, ...langs.map((l) => rates[l] ?? 0));
  return (
    <div className="rate-bars">
      {langs.map((l) => {
        const v = rates[l] ?? 0;
        return (
          <div key={l} className="rate-row" title={`${LANG_LABEL[l]}: ${(v * 100).toFixed(1)}% of ${l.toUpperCase()} items`}>
            <span className="rate-lang">{LANG_LABEL[l]}</span>
            <span className="rate-track">
              <span className="rate-fill" style={{ width: `${(v / max) * 100}%`, background: `var(--lang-${l})` }} />
            </span>
            <span className="rate-val num">{v === 0 ? "0%" : `${(v * 100).toFixed(1)}%`}</span>
          </div>
        );
      })}
    </div>
  );
}
