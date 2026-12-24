import { useState } from "react";

import { api } from "../api/client";
import type { AggLang, Fmt, Lang, PackSummary } from "../api/types";
import { AGG_LANGS, LANGS } from "../api/types";
import { LangTag, Section } from "../components/bits";
import { Badge, Button, Drawer, EmptyState, PageHeader, Spinner } from "../components/ui";
import { fmtDate, fmtInt, fmtMagnitude, fmtTokens, LANG_LABEL } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { metricDef, useRegistry } from "../lib/registry";
import { DeviationList } from "./Results";

const CAL_LABEL: Record<string, string> = {
  noise_floor: "Noise floor",
  noise_floor_provisional: "Noise floor is provisional (measured on an earlier pack's runs)",
  mdd: "Smallest detectable difference (MDD)",
  judge_canary_baseline: "Judge canary baseline",
  replicates: "Replicate runs",
  mdd_note: "About the MDD",
};

/** A calibration number: a plain number, or {value, lo, hi} (API-CONTRACT "Calibration"). */
function calNumber(v: unknown): number | null {
  if (typeof v === "number") return v;
  if (v && typeof v === "object" && typeof (v as { value?: unknown }).value === "number") return (v as { value: number }).value;
  return null;
}

/** `{lang: number | {value, lo, hi}}` -> the per-language numbers, or null when `v` is not that shape. */
export function perLanguage(v: unknown): Partial<Record<AggLang, number>> | null {
  if (!v || typeof v !== "object" || Array.isArray(v)) return null;
  const entries = Object.entries(v as Record<string, unknown>);
  if (!entries.length || !entries.every(([k, x]) => (AGG_LANGS as string[]).includes(k) && calNumber(x) !== null)) return null;
  return Object.fromEntries(entries.map(([k, x]) => [k, calNumber(x)])) as Partial<Record<AggLang, number>>;
}

/** One calibration value, rendered for reading (UI review m9): numbers in the headline's units, per-language
 * maps as a small EN/RU/ZH/Overall table, notes as prose; anything else falls back to compact JSON. */
export function CalValue({ k, v, fmt }: { k: string; v: unknown; fmt: Fmt | undefined }) {
  const sized = k === "noise_floor" || k === "mdd";
  const show = (x: number) => (sized && fmt ? fmtMagnitude(fmt, x) : String(x));
  if (typeof v === "string") return <dd className="cal-note">{v}</dd>;
  const n = calNumber(v);
  if (n !== null) return <dd className="num">{show(n)}</dd>;
  const per = perLanguage(v);
  if (per) {
    const langs = AGG_LANGS.filter((l) => per[l] !== undefined);
    return (
      <dd>
        <table className="cal-table">
          <thead>
            <tr>
              {langs.map((l) => (
                <th key={l} scope="col">
                  {LANG_LABEL[l]}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            <tr>
              {langs.map((l) => (
                <td key={l} className="num">
                  {show(per[l]!)}
                </td>
              ))}
            </tr>
          </tbody>
        </table>
      </dd>
    );
  }
  return <dd className="num">{JSON.stringify(v)}</dd>;
}

/**
 * counts "<lang>/<topic>/<family>" -> a table. Columns are the families when the pack has them
 * (generate), otherwise the topics (extract), otherwise one "All" column (adjudication). When
 * families are columns, each language gets one row per topic so the table stays narrow.
 */
export function countsTable(p: PackSummary) {
  const parsed = Object.entries(p.counts).map(([k, n]) => {
    const [lang, topic = "-", family = "-"] = k.split("/");
    return { lang: lang as Lang, topic, family, n };
  });
  const byFamily = parsed.some((x) => x.family !== "-");
  const colOf = (x: (typeof parsed)[number]) => (byFamily ? x.family : x.topic === "-" ? "All" : x.topic);
  const rowOf = (x: (typeof parsed)[number]) => (byFamily && x.topic !== "-" ? `${x.lang}/${x.topic}` : x.lang);
  const cols = [...new Set(parsed.map(colOf))].sort();
  const rows: { key: string; lang: Lang; topic: string | null }[] = [];
  for (const l of LANGS)
    for (const x of parsed.filter((y) => y.lang === l)) {
      const key = rowOf(x);
      if (!rows.some((r) => r.key === key)) rows.push({ key, lang: l, topic: key.includes("/") ? x.topic : null });
    }
  rows.sort((a, b) => LANGS.indexOf(a.lang) - LANGS.indexOf(b.lang) || (a.topic ?? "").localeCompare(b.topic ?? ""));
  const cell: Record<string, number> = {};
  for (const x of parsed) cell[`${rowOf(x)}|${colOf(x)}`] = (cell[`${rowOf(x)}|${colOf(x)}`] ?? 0) + x.n;
  return { cols, rows, cell };
}

function PackCounts({ p }: { p: PackSummary }) {
  const { cols, rows, cell } = countsTable(p);
  const max = Math.max(1, ...Object.values(cell));
  const total = (key: string) => cols.reduce((a, c) => a + (cell[`${key}|${c}`] ?? 0), 0);
  return (
    <div className="grid-wrap">
      <table className="metric-grid counts-grid">
        <caption className="visually-hidden">Items by language, topic and family</caption>
        <thead>
          <tr>
            <th scope="col">Language</th>
            {rows.some((r) => r.topic) && <th scope="col">Topic</th>}
            {cols.map((c) => (
              <th key={c} scope="col" className="num-col">
                {c}
              </th>
            ))}
            <th scope="col" className="num-col">
              Total
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={r.key} className={i > 0 && rows[i - 1].lang !== r.lang ? "lang-break" : undefined}>
              <th scope="row">{(i === 0 || rows[i - 1].lang !== r.lang) && <LangTag lang={r.lang} full />}</th>
              {r.topic !== null && <td>{r.topic}</td>}
              {cols.map((c) => {
                const n = cell[`${r.key}|${c}`] ?? 0;
                return (
                  <td key={c} className="num-col heat" style={{ ["--heat" as string]: `${Math.round((n / max) * 100)}%` }}>
                    <span className="num">{n}</span>
                  </td>
                );
              })}
              <td className="num-col overall">
                <span className="num">{fmtInt(total(r.key))}</span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function PacksPage() {
  const reg = useRegistry();
  const packs = useLoad(() => api.packs(), []);
  const [open, setOpen] = useState<string | null>(null);
  const manifest = useLoad(() => (open ? api.pack(open) : Promise.resolve(null)), [open]);

  return (
    <div className="page">
      <PageHeader title="Packs" description="The frozen item sets each endpoint is scored on. Every run of a pack sees exactly the same inputs." />
      {packs.loading && !packs.data ? (
        <div className="loading">
          <Spinner /> Loading packs
        </div>
      ) : packs.error ? (
        <EmptyState tone="error" title="Packs could not be loaded" description={packs.error} action={{ label: "Try again", onClick: packs.reload }} />
      ) : !packs.data?.length ? (
        <EmptyState title="No packs are installed" description="Packs are built on the dev box and installed with the kmeval deploy script." />
      ) : (
        packs.data.map((p) => {
          const def = reg.suites[p.suite];
          const n = Object.values(p.counts).reduce((a, b) => a + b, 0);
          return (
            <Section
              key={p.pack_id}
              id={`pack-${p.pack_id}`}
              title={
                <>
                  {def.endpoint} <span className="muted">{def.title}</span>
                </>
              }
              description={
                <>
                  Pack <span className="mono">{p.pack_id}</span>, version {p.version}, built for AgentKM <span className="mono">{p.km_sha}</span>
                  {!!p.also_km_shas?.length && (
                    <>
                      {" "}
                      and unchanged under <span className="mono">{p.also_km_shas.join(", ")}</span>
                    </>
                  )}
                  , installed{" "}
                  {fmtDate(p.installed_at)}.
                </>
              }
              actions={
                <Button size="sm" onClick={() => setOpen(p.pack_id)}>
                  Full manifest
                </Button>
              }
            >
              <div className="pack-facts">
                <div>
                  <p className="fact-k">Items</p>
                  <p className="fact-v num">{fmtInt(n)}</p>
                </div>
                <div>
                  <p className="fact-k">Planned output tokens</p>
                  <p className="fact-v num">{fmtTokens(p.budget_output_tokens)}</p>
                </div>
                <div>
                  <p className="fact-k">Judge</p>
                  <p className="fact-v">{p.judge ? p.judge.model : "None (scored against gold)"}</p>
                  {p.judge && <p className="muted small">{p.judge.locality}</p>}
                </div>
                <div>
                  <p className="fact-k">Calibration</p>
                  {Object.keys(p.calibration).length ? (
                    <dl className="kv compact">
                      {Object.entries(p.calibration).map(([k, v]) => (
                        <div key={k}>
                          <dt>{CAL_LABEL[k] ?? k.replace(/_/g, " ")}</dt>
                          <CalValue k={k} v={v} fmt={metricDef(reg, p.suite, def.headline)?.fmt} />
                        </div>
                      ))}
                    </dl>
                  ) : (
                    <Badge tone="warn">Not calibrated yet</Badge>
                  )}
                </div>
              </div>
              <h3 className="sub-title">Items by language, topic and family</h3>
              <PackCounts p={p} />
              <h3 className="sub-title">Deviations from production</h3>
              <DeviationList items={p.deviations} />
            </Section>
          );
        })
      )}
      <Drawer open={open !== null} onClose={() => setOpen(null)} title={open ?? ""} subtitle="MANIFEST.json" width={640}>
        {manifest.loading ? <Spinner /> : manifest.error ? <p>{manifest.error}</p> : <pre className="json">{JSON.stringify(manifest.data, null, 2)}</pre>}
      </Drawer>
    </div>
  );
}
