import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { EntityGraph as EntityGraphPayload } from "../api/types";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, getEntityGraph: vi.fn() };
});
import { getEntityGraph } from "../api/client";

import { EntityGraph } from "./EntityGraph";

const getEntityGraphMock = vi.mocked(getEntityGraph);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const payload: EntityGraphPayload = {
  nodes: [
    {
      entity_id: "e-focus",
      canonical_name: "Titanium Alloy VT6",
      entity_class: "instance",
      entity_type: "material",
      claim_count: 12,
      has_page: true,
    },
    {
      entity_id: "e-neighbor-1",
      canonical_name: "Tensile Strength",
      entity_class: "reference",
      entity_type: "property",
      claim_count: 4,
      has_page: true,
    },
    {
      entity_id: "e-neighbor-2",
      canonical_name: "GOST 19807",
      entity_class: "instance",
      entity_type: "standard",
      claim_count: 1,
      has_page: false,
    },
  ],
  edges: [
    {
      subj_id: "e-focus",
      obj_id: "e-neighbor-1",
      predicate: "has_property",
      quote: "VT6 exhibits a tensile strength of 950 MPa",
      extraction_conf: 0.91,
    },
    {
      subj_id: "e-focus",
      obj_id: "e-neighbor-2",
      predicate: "conforms_to",
      quote: "VT6 conforms to GOST 19807",
      extraction_conf: 0.88,
    },
  ],
  truncated: false,
};

describe("EntityGraph", () => {
  it("fetches and renders a mocked payload: focus + neighbor nodes, labeled", async () => {
    getEntityGraphMock.mockResolvedValue(payload);
    render(<EntityGraph entityId="e-focus" hops={1} onNavigate={() => {}} />);

    expect(await screen.findByText("Titanium Alloy VT6")).toBeTruthy();
    expect(screen.getByText("Tensile Strength")).toBeTruthy();
    expect(screen.getByText("GOST 19807")).toBeTruthy();
    expect(getEntityGraphMock).toHaveBeenCalledWith("e-focus", 1);
  });

  it("calls onNavigate when a has_page node is activated (click)", async () => {
    getEntityGraphMock.mockResolvedValue(payload);
    const onNavigate = vi.fn();
    render(<EntityGraph entityId="e-focus" hops={1} onNavigate={onNavigate} />);

    const neighbor = await screen.findByText("Tensile Strength");
    fireEvent.click(neighbor.closest('[role="button"]') ?? neighbor);
    expect(onNavigate).toHaveBeenCalledWith("e-neighbor-1");
  });

  it("a node with no page opens too, by click and by key, and its name says it has none", async () => {
    getEntityGraphMock.mockResolvedValue(payload);
    const onNavigate = vi.fn();
    render(<EntityGraph entityId="e-focus" hops={1} onNavigate={onNavigate} />);

    const noPageNode = await screen.findByText("GOST 19807");
    const button = noPageNode.closest('[role="button"]') as Element;
    expect(button.getAttribute("aria-label")).toMatch(/\(no page: /);
    fireEvent.click(button);
    fireEvent.keyDown(button, { key: "Enter" });
    expect(onNavigate.mock.calls).toEqual([["e-neighbor-2"], ["e-neighbor-2"]]);
  });

  it("renders an honest truncated banner when the graph is clipped", async () => {
    getEntityGraphMock.mockResolvedValue({ ...payload, truncated: true });
    render(<EntityGraph entityId="e-focus" hops={1} onNavigate={() => {}} />);

    await screen.findByText("Titanium Alloy VT6");
    expect(screen.getByText(/showing 3 of many/i)).toBeTruthy();
  });

  it("does not render a truncated banner when the graph is complete", async () => {
    getEntityGraphMock.mockResolvedValue(payload);
    render(<EntityGraph entityId="e-focus" hops={1} onNavigate={() => {}} />);

    await screen.findByText("Titanium Alloy VT6");
    expect(screen.queryByText(/showing .* of many/i)).toBeNull();
  });

  it("renders an empty state when the entity has no neighbors", async () => {
    getEntityGraphMock.mockResolvedValue({ nodes: [], edges: [], truncated: false });
    render(<EntityGraph entityId="e-lonely" hops={1} onNavigate={() => {}} />);

    expect(await screen.findByText(/no neighbors/i)).toBeTruthy();
  });

  it("shows a loading state before the fetch resolves", () => {
    getEntityGraphMock.mockReturnValue(new Promise(() => {}));
    render(<EntityGraph entityId="e-focus" hops={1} onNavigate={() => {}} />);
    expect(screen.getByRole("status")).toBeTruthy();
  });

  it("shows an error state when the fetch fails", async () => {
    getEntityGraphMock.mockRejectedValue(new Error("graph endpoint unavailable"));
    render(<EntityGraph entityId="e-focus" hops={1} onNavigate={() => {}} />);
    expect(await screen.findByText(/graph endpoint unavailable/i)).toBeTruthy();
  });

  it("the hop toggle switches between 1 and 2 hops and refetches", async () => {
    getEntityGraphMock.mockResolvedValue(payload);
    render(<EntityGraph entityId="e-focus" hops={1} onNavigate={() => {}} />);
    await screen.findByText("Titanium Alloy VT6");
    expect(getEntityGraphMock).toHaveBeenCalledWith("e-focus", 1);

    const twoHopBtn = screen.getByRole("button", { name: /2 hops?/i });
    fireEvent.click(twoHopBtn);

    await waitFor(() => expect(getEntityGraphMock).toHaveBeenCalledWith("e-focus", 2));
    expect(twoHopBtn.getAttribute("aria-pressed")).toBe("true");
  });

  it("navigating to a new entity after a 2-hop toggle triggers exactly one fetch (gate m2)", async () => {
    getEntityGraphMock.mockResolvedValue(payload);
    const { rerender } = render(<EntityGraph entityId="e-focus" hops={1} onNavigate={() => {}} />);
    await screen.findByText("Titanium Alloy VT6");

    // Toggle to 2 hops on the current entity (a legitimate refetch).
    fireEvent.click(screen.getByRole("button", { name: /2 hops?/i }));
    await waitFor(() => expect(getEntityGraphMock).toHaveBeenCalledWith("e-focus", 2));

    // Now navigate to a different entity. The hop radius resets to the default
    // in the SAME render as the id change, so only ONE fetch fires for e-other
    // — not a stale (e-other, 2) followed by (e-other, 1).
    getEntityGraphMock.mockClear();
    rerender(<EntityGraph entityId="e-other" hops={1} onNavigate={() => {}} />);
    await waitFor(() => expect(getEntityGraphMock).toHaveBeenCalledWith("e-other", 1));
    expect(getEntityGraphMock).toHaveBeenCalledTimes(1);
  });

  it("folds entity_class into each node's accessible name (WCAG 1.4.1, not color-only)", async () => {
    getEntityGraphMock.mockResolvedValue(payload);
    render(<EntityGraph entityId="e-focus" hops={1} onNavigate={() => {}} />);
    await screen.findByText("Titanium Alloy VT6");

    // A reference node's accessible name must literally say "reference"; an
    // instance node's must say "instance" — the color fill is not the only
    // channel carrying entity_class.
    expect(screen.getByLabelText(/Tensile Strength — reference\//)).toBeTruthy();
    expect(screen.getByLabelText(/GOST 19807 — instance\//)).toBeTruthy();
    // The legend is not aria-hidden — its reference/instance words are readable.
    expect(screen.getByRole("group", { name: /color key/i })).toBeTruthy();
  });

  it("colors a reference node with the reference style and labels the legend 'reference' (gate M2)", async () => {
    getEntityGraphMock.mockResolvedValue(payload);
    const { container } = render(<EntityGraph entityId="e-focus" hops={1} onNavigate={() => {}} />);
    await screen.findByText("Titanium Alloy VT6");

    const circleFor = (name: string) =>
      container.querySelector<SVGCircleElement>(`g[aria-label^="${name}"] circle`)!;
    // The reference node and an instance node must NOT share a fill class —
    // the pre-fix "concept" mismatch collapsed every reference node onto the
    // instance style.
    const refClass = circleFor("Tensile Strength").getAttribute("class") ?? "";
    const instClass = circleFor("GOST 19807").getAttribute("class") ?? "";
    expect(refClass).not.toBe(instClass);

    // Legend swatch text reads "reference", never "concept".
    const legend = screen.getByRole("group", { name: /color key/i });
    expect(legend.textContent).toMatch(/reference/);
    expect(legend.textContent).not.toMatch(/concept/);
  });

  it("clusters linked nodes closer than unlinked ones (link force is wired)", async () => {
    // Two disjoint linked pairs, no cross-links. With a link force present the
    // members of each pair must end up closer to each other than to a node in
    // the other pair. The simulation is deterministic (fixed circle seed, no
    // RNG in charge/link/collide), so this is a stable assertion.
    const linked: EntityGraphPayload = {
      nodes: [
        {
          entity_id: "a",
          canonical_name: "A",
          entity_class: "reference",
          entity_type: "t",
          claim_count: 3,
          has_page: false,
        },
        {
          entity_id: "b",
          canonical_name: "B",
          entity_class: "reference",
          entity_type: "t",
          claim_count: 3,
          has_page: false,
        },
        {
          entity_id: "c",
          canonical_name: "C",
          entity_class: "instance",
          entity_type: "t",
          claim_count: 3,
          has_page: false,
        },
        {
          entity_id: "d",
          canonical_name: "D",
          entity_class: "instance",
          entity_type: "t",
          claim_count: 3,
          has_page: false,
        },
      ],
      edges: [
        { subj_id: "a", obj_id: "b", predicate: "p", quote: "q", extraction_conf: 0.9 },
        { subj_id: "c", obj_id: "d", predicate: "p", quote: "q", extraction_conf: 0.9 },
      ],
      truncated: false,
    };
    getEntityGraphMock.mockResolvedValue(linked);
    const { container } = render(<EntityGraph entityId="a" hops={1} onNavigate={() => {}} />);
    await screen.findByText("A");

    const pos = new Map<string, { x: number; y: number }>();
    for (const g of container.querySelectorAll<SVGGElement>("g[aria-label][transform]")) {
      const name = g.getAttribute("aria-label")!.charAt(0); // "A"/"B"/"C"/"D"
      const m = /translate\(([-\d.]+),\s*([-\d.]+)\)/.exec(g.getAttribute("transform")!);
      if (m) pos.set(name, { x: parseFloat(m[1]), y: parseFloat(m[2]) });
    }
    const dist = (p: string, q: string) =>
      Math.hypot(pos.get(p)!.x - pos.get(q)!.x, pos.get(p)!.y - pos.get(q)!.y);

    // Each linked pair is tighter than the gap between the two clusters.
    expect(dist("A", "B")).toBeLessThan(dist("A", "C"));
    expect(dist("C", "D")).toBeLessThan(dist("A", "C"));
  });
});

describe("EntityGraph Arabic-script labels (Farsi DESIGN §2.10 item 9)", () => {
  it("an Arabic-script name gets the Arabic label class; a Latin name does not", async () => {
    getEntityGraphMock.mockResolvedValue({
      ...payload,
      nodes: [{ ...payload.nodes[0], canonical_name: "تهران" }, ...payload.nodes.slice(1)],
    });
    render(<EntityGraph entityId="e-focus" hops={1} onNavigate={() => {}} />);
    const fa = await screen.findByText("تهران");
    expect(fa.getAttribute("class") ?? "").toMatch(/labelArabic/);
    expect(screen.getByText("Tensile Strength").getAttribute("class") ?? "").not.toMatch(
      /labelArabic/,
    );
  });
});
