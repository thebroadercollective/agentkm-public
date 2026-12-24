// Kitchen-sink review harness (Wave 6a A1a; session 138 L-S rebuilt it for the
// "Apparatus" system). Not part of the SPA route table: served as its own Vite
// HTML entry (../../kitchen-sink.html -> ../kitchen-sink.tsx). Renders every
// primitive from components/ui plus Markdown, AnswerView/CitationRail and the
// EntityGraph stub. The default view shows a light sheet and a dark sheet side
// by side (nested [data-theme] scopes, see tokens.css); "Current theme" shows
// one sheet in the page's own theme.
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";

import type { Citation } from "../api/types";
import { AnswerView } from "../components/AnswerView";
import { CitationRail } from "../components/CitationRail";
import { WIRE_CITATIONS } from "../components/citationFixtures";
import { EntityGraph } from "../components/EntityGraph";
import { Markdown } from "../components/Markdown";
import {
  Badge,
  Button,
  Card,
  Drawer,
  EmptyState,
  FilterBar,
  Icon,
  IconButton,
  Kbd,
  Modal,
  PageHeader,
  Segmented,
  Select,
  Spinner,
  StatusLine,
  Table,
  Tabs,
  ThemeToggle,
  Toast,
  Tooltip,
} from "../components/ui";
import type { BadgeTone } from "../components/ui/Badge";
import type { ButtonVariant } from "../components/ui/Button";
import type { IconName } from "../components/ui/Icon";
import styles from "./KitchenSink.module.css";

const TOKEN_SWATCHES = [
  "--paper",
  "--surface",
  "--surface-raised",
  "--ink",
  "--muted",
  "--rule",
  "--rule-strong",
  "--verdigris",
  "--verdigris-tint",
  "--verdigris-hover",
  "--amber",
  "--amber-tint",
  "--signal-red",
  "--signal-red-tint",
  "--code-surface",
];

const ICONS: IconName[] = [
  "ask",
  "inspector",
  "browse",
  "review",
  "tensions",
  "admin",
  "saved",
  "recent",
  "thread",
  "search",
  "copy",
  "external",
  "check",
  "info",
  "warning",
  "error",
  "sun",
  "moon",
  "system",
  "sign-out",
  "menu",
  "close",
];

const TYPE_SCALE: [string, string][] = [
  ["6", "29 display"],
  ["5", "24 page heading"],
  ["4", "20 section heading"],
  ["3", "16.8 emphasis"],
  ["2", "14 interface text"],
  ["1", "12 caption"],
];

const BADGE_TONES: BadgeTone[] = ["neutral", "accent", "ok", "warn", "error"];
const BUTTON_VARIANTS: ButtonVariant[] = ["primary", "secondary", "danger", "ghost"];

interface TensionRow {
  id: string;
  ttype: string;
  status: string;
  impact: number;
}

const TENSION_ROWS: TensionRow[] = [
  { id: "t1", ttype: "value_conflict", status: "open", impact: 0.91 },
  { id: "t2", ttype: "definition_conflict", status: "acknowledged", impact: 0.64 },
  { id: "t3", ttype: "value_conflict", status: "resolved", impact: 0.2 },
];

function cite(n: number): Citation {
  return {
    cite_id: n,
    chunk_id: `chunk-${n}`,
    doc_id: `doc-${n}`,
    doc_title: `Doc ${n}`,
    page: null,
    char_start: 0,
    char_end: 5,
    visual: false,
  };
}

const CLAIM_ANSWER_SAMPLE = [
  "Pump P-1 is rated for 16 bar [3], as its manual also states [2].",
  "",
  "See the entity page [1]; a citation of an unknown kind [4] must stay visible.",
].join("\n");

const MARKDOWN_SAMPLE = [
  "## Свойства стали 40Х",
  "",
  "Плотность указана для комнатной температуры. [1]",
  "",
  "| Property | Value | Source tier |",
  "| --- | ---: | :---: |",
  "| Density | 7.85 g/cm3 | 1 |",
  "| Melting point | 1500 C | 1 |",
  "",
  "- **Key fact.** [1]",
  "- Secondary note [2]",
].join("\n");

type SheetMode = "both" | "current";

export function KitchenSink() {
  const [mode, setMode] = useState<SheetMode>("both");
  return (
    <div className={styles.root}>
      <div className={styles.top}>
        <h1 className={styles.h1}>Kitchen sink</h1>
        <div className={styles.row}>
          <Segmented<SheetMode>
            aria-label="Sheets"
            value={mode}
            onChange={setMode}
            options={[
              { value: "both", label: "Light and dark" },
              { value: "current", label: "Current theme" },
            ]}
          />
          <ThemeToggle />
        </div>
      </div>
      {mode === "both" ? (
        <div className={styles.sheets}>
          <section data-theme="light" className={styles.sheet} aria-label="Light theme">
            <Sheet />
          </section>
          <section data-theme="dark" className={styles.sheet} aria-label="Dark theme">
            <Sheet />
          </section>
        </div>
      ) : (
        <section className={styles.sheet} aria-label="Current theme">
          <Sheet />
        </section>
      )}
    </div>
  );
}

function Sheet() {
  const [tab, setTab] = useState("buttons");
  const [modalOpen, setModalOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [toastOpen, setToastOpen] = useState(true);
  const [filterType, setFilterType] = useState("");
  const [windowSize, setWindowSize] = useState("week");
  const [selectedCite, setSelectedCite] = useState<number | null>(null);

  return (
    <div className={styles.page}>
      <PageHeader
        title="Page header"
        description="A title, one plain sentence, and the page's actions."
        actions={
          <>
            <Button variant="ghost">Open by trace ID</Button>
            <Button variant="primary">New question</Button>
          </>
        }
      />

      <section className={styles.section} aria-label="Color tokens">
        <h2 className={styles.h2}>Colour tokens</h2>
        <div className={styles.swatches}>
          {TOKEN_SWATCHES.map((t) => (
            <div className={styles.swatch} key={t}>
              <div className={styles.swatchFill} style={{ background: `var(${t})` }} />
              <div className={styles.swatchLabel}>{t}</div>
            </div>
          ))}
        </div>
      </section>

      <section className={styles.section} aria-label="Type scale">
        <h2 className={styles.h2}>Type</h2>
        <div className={styles.typeScale}>
          {TYPE_SCALE.map(([n, label]) => (
            <p
              key={n}
              style={{ fontSize: `var(--font-size-${n})`, lineHeight: `var(--line-height-${n})` }}
            >
              {label}: Ответ проверен по источнику
            </p>
          ))}
          <p className="prose">
            Prose is set in Source Serif 4 at 17px: the pump is rated for 16 bar at 20 °C, as its
            manual states. Плотность стали 40Х указана для комнатной температуры. 密度按室温给出。
          </p>
          <p>
            Identifiers use mono: <code>7f3a9c2e-trace</code>
          </p>
        </div>
      </section>

      <section className={styles.section} aria-label="Buttons">
        <h2 className={styles.h2}>Buttons and controls</h2>
        <div className={styles.row}>
          {BUTTON_VARIANTS.map((v) => (
            <Button key={v} variant={v}>
              {v.charAt(0).toUpperCase() + v.slice(1)}
            </Button>
          ))}
          <Button size="sm">Small</Button>
          <Button size="lg" variant="primary">
            Large
          </Button>
          <Button disabled>Disabled</Button>
        </div>
        <div className={styles.row}>
          <IconButton icon="copy" label="Copy answer" />
          <IconButton icon="external" label="Open page" variant="secondary" />
          <IconButton icon="close" label="Close" size="sm" />
          <Tooltip content="Copies the answer without citation marks">
            <Button variant="ghost">Hover for a tooltip</Button>
          </Tooltip>
          <span>
            Press <Kbd>Ctrl</Kbd> <Kbd>Enter</Kbd> to ask
          </span>
        </div>
        <div className={styles.row}>
          <Segmented
            aria-label="Window"
            value={windowSize}
            onChange={setWindowSize}
            options={[
              { value: "day", label: "Day" },
              { value: "week", label: "Week" },
              { value: "month", label: "Month" },
            ]}
          />
        </div>
      </section>

      <section className={styles.section} aria-label="Icons">
        <h2 className={styles.h2}>Icons</h2>
        <div className={styles.row}>
          {ICONS.map((n) => (
            <span key={n} className={styles.icon} title={n}>
              <Icon name={n} size={20} />
            </span>
          ))}
        </div>
      </section>

      <section className={styles.section} aria-label="Badges">
        <h2 className={styles.h2}>Badge</h2>
        <div className={styles.row}>
          {BADGE_TONES.map((t) => (
            <Badge key={t} tone={t}>
              {t}
            </Badge>
          ))}
        </div>
      </section>

      <section className={styles.section} aria-label="Card">
        <h2 className={styles.h2}>Card</h2>
        <Card>A bordered surface for a genuinely separate object. Use sparingly.</Card>
      </section>

      <section className={styles.section} aria-label="Tabs">
        <h2 className={styles.h2}>Tabs</h2>
        <Tabs
          aria-label="Kitchen sink demo tabs"
          tabs={[
            { id: "buttons", label: "Quarantine" },
            { id: "jobs", label: "Jobs" },
            { id: "eval", label: "Eval" },
          ]}
          activeId={tab}
          onChange={setTab}
        />
        <p role="tabpanel" aria-label={`Active tab ${tab}`}>
          Active tab: <code>{tab}</code>
        </p>
      </section>

      <section className={styles.section} aria-label="Filters and Select">
        <h2 className={styles.h2}>FilterBar and Select</h2>
        <FilterBar onClear={() => setFilterType("")}>
          <Select
            label="Type"
            value={filterType}
            onChange={setFilterType}
            options={[
              { value: "", label: "All types" },
              { value: "value_conflict", label: "Value conflict" },
              { value: "definition_conflict", label: "Definition conflict" },
            ]}
          />
        </FilterBar>
      </section>

      <section className={styles.section} aria-label="Table">
        <h2 className={styles.h2}>Table</h2>
        <Table
          caption="Tensions"
          rowKey={(r: TensionRow) => r.id}
          rows={filterType ? TENSION_ROWS.filter((r) => r.ttype === filterType) : TENSION_ROWS}
          onRowClick={() => {}}
          columns={[
            { key: "ttype", header: "Type" },
            { key: "status", header: "Status" },
            {
              key: "impact",
              header: "Impact",
              align: "right",
              render: (r: TensionRow) => r.impact.toFixed(2),
            },
          ]}
        />
      </section>

      <section className={styles.section} aria-label="Toast and StatusLine">
        <h2 className={styles.h2}>Toast and StatusLine</h2>
        <div className={styles.column}>
          <StatusLine tone="info">Publishing…</StatusLine>
          <StatusLine tone="ok">Saved.</StatusLine>
          <StatusLine tone="warn">3 tensions need re-evaluation.</StatusLine>
          <StatusLine tone="error">Publish failed: stale revision.</StatusLine>
        </div>
        {toastOpen ? (
          <Toast tone="ok" message="Tension resolved." onDismiss={() => setToastOpen(false)} />
        ) : (
          <div className={styles.row}>
            <Button size="sm" onClick={() => setToastOpen(true)}>
              Show toast again
            </Button>
          </div>
        )}
      </section>

      <section className={styles.section} aria-label="EmptyState and Spinner">
        <h2 className={styles.h2}>EmptyState and Spinner</h2>
        <div className={styles.row}>
          <Spinner />
          <Spinner size="sm" label="Loading tensions…" />
        </div>
        <EmptyState
          title="No tensions match."
          description="Try clearing filters."
          action={{ label: "Clear filters", onClick: () => setFilterType("") }}
        />
        <EmptyState title="Failed to load queue." tone="error" />
      </section>

      <section className={styles.section} aria-label="Modal and Drawer">
        <h2 className={styles.h2}>Modal and Drawer</h2>
        <div className={styles.row}>
          <Button onClick={() => setModalOpen(true)}>Open resolve form</Button>
          <Button onClick={() => setDrawerOpen(true)}>Open sources drawer</Button>
        </div>
        <Modal
          open={modalOpen}
          onClose={() => setModalOpen(false)}
          title="Resolve tension"
          footer={
            <>
              <Button variant="ghost" onClick={() => setModalOpen(false)}>
                Cancel
              </Button>
              <Button variant="primary" onClick={() => setModalOpen(false)}>
                Resolve
              </Button>
            </>
          }
        >
          <p>Rationale and citation form would go here.</p>
        </Modal>
        <Drawer
          open={drawerOpen}
          onClose={() => setDrawerOpen(false)}
          title="Sources"
          subtitle="Pump P-1 manual, page 3"
        >
          <p className="prose">The pump is rated for 16 bar at 20 °C.</p>
        </Drawer>
      </section>

      <section className={styles.section} aria-label="Markdown">
        <h2 className={styles.h2}>Markdown (with a table)</h2>
        <Markdown
          markdown={MARKDOWN_SAMPLE}
          citations={[cite(1), cite(2)]}
          onCiteClick={() => {}}
        />
      </section>

      {/* Session 112 lane L-FE (OI-509): the answer + rail composition Ask.tsx renders, fed the
          WIRE citations (page, chunk, claim row, and an unknown kind as the known-worse). */}
      <section className={styles.section} aria-label="Answer with claim-row citations">
        <h2 className={styles.h2}>Answer and CitationRail</h2>
        <div className={styles.answer}>
          <div className={styles.answerBody}>
            <AnswerView
              markdown={CLAIM_ANSWER_SAMPLE}
              citations={WIRE_CITATIONS}
              onCiteClick={setSelectedCite}
              activeCiteId={selectedCite}
            />
          </div>
          {/* The rail links to pages (react-router Link); the kitchen sink has no app router. */}
          <MemoryRouter>
            <CitationRail
              citations={WIRE_CITATIONS}
              activeCiteId={selectedCite}
              onSelect={setSelectedCite}
            />
          </MemoryRouter>
        </div>
      </section>

      <section className={styles.section} aria-label="EntityGraph stub">
        <h2 className={styles.h2}>EntityGraph</h2>
        <EntityGraph entityId="e-demo" hops={1} onNavigate={() => {}} />
      </section>
    </div>
  );
}
