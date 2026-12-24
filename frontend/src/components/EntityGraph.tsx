// D3 1–2 hop neighborhood graph (Wave 6a Task A4 — fills the A1a stub).
//
// Layout: d3-force computes node positions. The simulation is stopped and
// ticked synchronously to (near-)completion once per fetch (useMemo, keyed
// on the payload identity) rather than driven by a `tick` event + animation
// loop — deterministic, cheap at the `graph_max_nodes` cap (60), and trivial
// to test (no async layout to await). Rendering itself is plain React/SVG —
// no D3 DOM/selection manipulation — so keyboard focus, aria labels and
// onClick are ordinary JSX, not imperative d3 event binding.
import * as d3 from "d3";
import { useEffect, useMemo, useState } from "react";

import { getEntityGraph } from "../api/client";
import type {
  EntityGraph as EntityGraphPayload,
  EntityGraphEdge,
  EntityGraphNode,
} from "../api/types";
import { hasArabicScript } from "./bidi";
import styles from "./EntityGraph.module.css";
import { EmptyState } from "./ui/EmptyState";
import { Spinner } from "./ui/Spinner";

export interface EntityGraphProps {
  entityId: string;
  hops: 1 | 2;
  onNavigate: (entityId: string) => void;
}

const WIDTH = 640;
const HEIGHT = 420;
const MIN_RADIUS = 8;
const MAX_RADIUS = 24;
const LABEL_MARGIN = 22;
const X_MARGIN = 70;

interface SimNode extends d3.SimulationNodeDatum {
  id: string;
}

interface SimLink extends d3.SimulationLinkDatum<SimNode> {
  source: string | SimNode;
  target: string | SimNode;
}

interface Positioned {
  node: EntityGraphNode;
  x: number;
  y: number;
  r: number;
}

interface LaidOutEdge {
  key: string;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  predicate: string;
  quote: string;
  extractionConf: number;
}

/** Runs the force simulation to completion synchronously and returns each
 * node's final (x, y) — no animation, no async tick loop (see file header).
 * A link force pulls related nodes together so the layout *reads* the
 * neighborhood: connected entities cluster and hop-distance becomes spatial. */
function layoutPositions(
  nodes: EntityGraphNode[],
  edges: EntityGraphEdge[],
): Map<string, { x: number; y: number }> {
  const simNodes: SimNode[] = nodes.map((n) => ({ id: n.entity_id }));
  simNodes.forEach((n, i) => {
    // Deterministic seed on a small circle — avoids the d3 default's
    // shared-origin start (which can leave disconnected components
    // stacked at the exact same point after few ticks).
    const angle = (2 * Math.PI * i) / Math.max(1, simNodes.length);
    n.x = WIDTH / 2 + 40 * Math.cos(angle);
    n.y = HEIGHT / 2 + 40 * Math.sin(angle);
  });

  // Only links whose BOTH endpoints are present as nodes — a dangling edge
  // (far endpoint clipped by the node cap) would make forceLink throw.
  const nodeIds = new Set(simNodes.map((n) => n.id));
  const simLinks: SimLink[] = edges
    .filter((e) => nodeIds.has(e.subj_id) && nodeIds.has(e.obj_id))
    .map((e) => ({ source: e.subj_id, target: e.obj_id }));

  const simulation = d3
    .forceSimulation(simNodes)
    .force(
      "link",
      d3
        .forceLink<SimNode, SimLink>(simLinks)
        .id((n) => n.id)
        .distance(110)
        .strength(0.6),
    )
    .force("charge", d3.forceManyBody().strength(-220))
    .force("center", d3.forceCenter(WIDTH / 2, HEIGHT / 2))
    .force("collide", d3.forceCollide(MAX_RADIUS + 6))
    .stop();

  for (let i = 0; i < 300; i++) simulation.tick();

  // Clamp inside the viewBox with room for the label below each node (LABEL_MARGIN)
  // and for a centered label's width at the horizontal edges (X_MARGIN) — an
  // unpadded clamp lets a node's own label spill past the clipped SVG container.
  const positions = new Map<string, { x: number; y: number }>();
  for (const n of simNodes) {
    positions.set(n.id, {
      x: Math.max(X_MARGIN, Math.min(WIDTH - X_MARGIN, n.x ?? WIDTH / 2)),
      y: Math.max(MAX_RADIUS, Math.min(HEIGHT - MAX_RADIUS - LABEL_MARGIN, n.y ?? HEIGHT / 2)),
    });
  }
  return positions;
}

function useLayout(data: EntityGraphPayload | null): { nodes: Positioned[]; edges: LaidOutEdge[] } {
  return useMemo(() => {
    if (!data || data.nodes.length === 0) return { nodes: [], edges: [] };

    const positions = layoutPositions(data.nodes, data.edges);
    const maxClaimCount = Math.max(1, ...data.nodes.map((n) => n.claim_count));
    const radiusScale = d3
      .scaleSqrt()
      .domain([0, maxClaimCount])
      .range([MIN_RADIUS, MAX_RADIUS])
      .clamp(true);

    const nodes: Positioned[] = data.nodes.map((node) => {
      const p = positions.get(node.entity_id) ?? { x: WIDTH / 2, y: HEIGHT / 2 };
      return { node, x: p.x, y: p.y, r: radiusScale(node.claim_count) };
    });

    const byId = new Map(nodes.map((n) => [n.node.entity_id, n]));
    const edges: LaidOutEdge[] = data.edges
      .map((e, i) => {
        const subj = byId.get(e.subj_id);
        const obj = byId.get(e.obj_id);
        if (!subj || !obj) return null;
        return {
          key: `${e.subj_id}-${e.obj_id}-${e.predicate}-${i}`,
          x1: subj.x,
          y1: subj.y,
          x2: obj.x,
          y2: obj.y,
          predicate: e.predicate,
          quote: e.quote,
          extractionConf: e.extraction_conf,
        };
      })
      .filter((e): e is LaidOutEdge => e !== null);

    return { nodes, edges };
  }, [data]);
}

export function EntityGraph({ entityId, hops, onNavigate }: EntityGraphProps) {
  const [hopsState, setHopsState] = useState<1 | 2>(hops);
  const [prevEntityId, setPrevEntityId] = useState(entityId);
  const [data, setData] = useState<EntityGraphPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);

  // A new focus entity resets the hop radius back to the caller's default;
  // switching hops for the SAME entity is owned locally (no callback exists
  // on the pinned props to bubble a hops change up to the parent). The reset
  // happens DURING RENDER (React's "adjust state on prop change" pattern), not
  // in a separate effect, so `hopsState` is already `hops` by the time the
  // fetch effect runs — the effect then fires ONCE for the new entity instead
  // of once with the stale hop count then again after a reset effect commits
  // (gate m2's wasted double-fetch on toggle-then-navigate).
  if (entityId !== prevEntityId) {
    setPrevEntityId(entityId);
    setHopsState(hops);
  }

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    getEntityGraph(entityId, hopsState)
      .then((payload) => {
        if (!cancelled) {
          setData(payload);
          setLoading(false);
        }
      })
      .catch((e: unknown) => {
        if (!cancelled) {
          setError(e instanceof Error ? e.message : "failed to load neighborhood graph");
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [entityId, hopsState, reloadNonce]);

  const { nodes, edges } = useLayout(data);

  if (loading) {
    return (
      <div className={styles.wrapper}>
        <Spinner label="Loading neighborhood graph" />
      </div>
    );
  }

  if (error) {
    return (
      <div className={styles.wrapper}>
        <EmptyState
          title="Could not load the neighborhood graph"
          description={error}
          tone="error"
          action={{ label: "Retry", onClick: () => setReloadNonce((n) => n + 1) }}
        />
      </div>
    );
  }

  if (!data || nodes.length === 0) {
    return (
      <div className={styles.wrapper}>
        <HopToggle hopsState={hopsState} onChange={setHopsState} />
        <EmptyState
          title="No neighbors found"
          description="This entity has no extracted relations within the current radius."
        />
      </div>
    );
  }

  return (
    <div className={styles.wrapper}>
      <div className={styles.toolbar}>
        <HopToggle hopsState={hopsState} onChange={setHopsState} />
        <Legend />
      </div>
      {data.truncated && (
        <p className={styles.truncated} role="status">
          Showing {nodes.length} of many neighbors — the graph was truncated to stay within bounds.
        </p>
      )}
      <div className={styles.graphContainer}>
        <svg
          className={styles.svg}
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          role="img"
          aria-label={`Neighborhood graph, ${nodes.length} entities and ${edges.length} relations`}
        >
          <title>Entity neighborhood graph</title>
          <g>
            {edges.map((e) => (
              <line
                key={e.key}
                className={styles.edge}
                x1={e.x1}
                y1={e.y1}
                x2={e.x2}
                y2={e.y2}
                strokeWidth={Math.max(1, e.extractionConf * 2.5)}
              >
                <title>
                  {e.predicate} ({Math.round(e.extractionConf * 100)}% conf): {e.quote}
                </title>
              </line>
            ))}
          </g>
          <g>
            {nodes.map((p) => (
              <GraphNode
                key={p.node.entity_id}
                positioned={p}
                isFocus={p.node.entity_id === entityId}
                onNavigate={onNavigate}
              />
            ))}
          </g>
        </svg>
      </div>
    </div>
  );
}

function HopToggle({ hopsState, onChange }: { hopsState: 1 | 2; onChange: (hops: 1 | 2) => void }) {
  return (
    <div className={styles.hopToggle} role="group" aria-label="Neighborhood radius">
      {([1, 2] as const).map((h) => (
        <button
          key={h}
          type="button"
          className={h === hopsState ? styles.hopButtonActive : styles.hopButton}
          aria-pressed={h === hopsState}
          onClick={() => onChange(h)}
        >
          {h} hop{h === 2 ? "s" : ""}
        </button>
      ))}
    </div>
  );
}

function Legend() {
  // Real accessible text alternative — the color coding is a redundant visual
  // aid, never the sole channel (WCAG 1.4.1). Swatches are decorative
  // (aria-hidden); the "reference"/"instance" words carry the meaning and are
  // read by assistive tech.
  return (
    <div className={styles.legend} role="group" aria-label="Node color key">
      <span className={styles.legendItem}>
        <span className={`${styles.swatch} ${styles.swatchReference}`} aria-hidden="true" />{" "}
        reference
      </span>
      <span className={styles.legendItem}>
        <span className={`${styles.swatch} ${styles.swatchInstance}`} aria-hidden="true" /> instance
      </span>
    </div>
  );
}

function GraphNode({
  positioned,
  isFocus,
  onNavigate,
}: {
  positioned: Positioned;
  isFocus: boolean;
  onNavigate: (entityId: string) => void;
}) {
  const { node, x, y, r } = positioned;
  // Backend `entity_class` enum is "reference" | "instance" (entities.py /
  // Browse.tsx) — never "concept". Matching the wrong literal painted EVERY
  // reference node with the instance fill (gate M2).
  const classFill = node.entity_class === "reference" ? styles.nodeReference : styles.nodeInstance;
  // entity_class is folded into the accessible name so concept-vs-instance is
  // NOT conveyed by fill color alone (WCAG 1.4.1).
  const label = `${node.canonical_name} — ${node.entity_class}/${node.entity_type}, ${
    node.claim_count
  } claim${node.claim_count === 1 ? "" : "s"}${isFocus ? " (focus)" : ""}${
    node.has_page ? "" : " (no page: opens the list of what the documents say)"
  }`;

  function activate() {
    onNavigate(node.entity_id);
  }

  return (
    <g
      className={styles.node}
      transform={`translate(${x}, ${y})`}
      tabIndex={0}
      role="button"
      aria-label={label}
      onClick={activate}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          activate();
        }
      }}
    >
      <title>{label}</title>
      <circle
        className={[classFill, styles.clickable, isFocus ? styles.focus : ""]
          .filter(Boolean)
          .join(" ")}
        r={r}
      />
      {/* Farsi DESIGN §2.10 item 9: an Arabic-script name gets the Arabic-capable stack and a minimum size;
          every label is unicode-bidi: plaintext (EntityGraph.module.css). */}
      <text
        className={[styles.label, hasArabicScript(node.canonical_name) ? styles.labelArabic : ""]
          .filter(Boolean)
          .join(" ")}
        y={r + 14}
        textAnchor="middle"
      >
        {node.canonical_name}
      </text>
    </g>
  );
}
