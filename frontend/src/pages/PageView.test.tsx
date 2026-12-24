import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PageView, type PageMeta, type PageRevisionMeta } from "./PageView";

afterEach(cleanup);

const PAGE: PageMeta = {
  page_id: "p1",
  kind: "entity",
  entity_id: "e1",
  topic_slug: null,
  title: "Valve ЗД-25",
  current_rev: 2,
  // Real synth output ALWAYS starts with `# {entity_name}` (km/synth/entity_page.py:138,
  // topic_page.py:132) — byte-identical to `page.title` — which this component strips
  // (stripLeadingTitleHeading) so it doesn't duplicate the header's own <h1>.
  markdown: "# Valve ЗД-25\n\n## Properties\n\nRated pressure 5 MPa [[c:cluster-1]].",
  generator_version: "synth-v1",
};

const REVS: PageRevisionMeta[] = [
  {
    rev: 2,
    claim_set_hash: "hash-two-abcdef",
    generator_version: "synth-v1",
    diff_flagged: false,
    is_current: true,
    created_at: null,
  },
  {
    rev: 1,
    claim_set_hash: "hash-one-abcdef",
    generator_version: "synth-v1",
    diff_flagged: false,
    is_current: false,
    created_at: null,
  },
];

describe("PageView", () => {
  it("renders the current markdown (via shared Markdown) and a revision list", () => {
    render(<PageView page={PAGE} revisions={REVS} />);
    expect(screen.getByRole("heading", { name: "Revisions" })).toBeTruthy();
    expect(screen.getByText(/Rated pressure 5 MPa/)).toBeTruthy();
    expect(screen.getByText("current")).toBeTruthy(); // rev 2 flagged current
  });

  it("shows a placeholder when there is no published revision", () => {
    render(
      <PageView
        page={{ ...PAGE, markdown: null, current_rev: 0 }}
        revisions={REVS}
        onDiff={() => {}}
      />,
    );
    expect(screen.getByText(/No published revision/)).toBeTruthy();
    // there is no current revision to compare with
    expect(screen.queryByRole("button", { name: /diff vs current/ })).toBeNull();
  });

  it("a non-current revision offers a diff-vs-current button", () => {
    const onDiff = vi.fn();
    render(<PageView page={PAGE} revisions={REVS} onDiff={onDiff} />);
    fireEvent.click(screen.getByRole("button", { name: /diff vs current/ }));
    expect(onDiff).toHaveBeenCalledWith(1, 2); // from the older rev, to current
  });

  it("renders a [[c:...]] cluster marker as a [source] button that reports c:<cluster_id>", () => {
    const onSourceClick = vi.fn();
    render(<PageView page={PAGE} revisions={REVS} onSourceClick={onSourceClick} />);
    fireEvent.click(screen.getByRole("button", { name: "[source]" }));
    expect(onSourceClick).toHaveBeenCalledWith("c:cluster-1");
  });

  it("renders a [[rel:...]] relation marker as a [source] button that reports rel:<id>, never as text or a link", () => {
    const id = "0a000000-0000-4000-8000-00000000000a";
    const onSourceClick = vi.fn();
    const onWikiLink = vi.fn();
    const { container } = render(
      <PageView
        page={{ ...PAGE, markdown: `It uses the seal [[rel:${id}]].` }}
        revisions={REVS}
        onSourceClick={onSourceClick}
        onWikiLink={onWikiLink}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "[source]" }));
    expect(onSourceClick).toHaveBeenCalledWith(`rel:${id}`);
    expect(onWikiLink).not.toHaveBeenCalled();
    expect(container.textContent).not.toContain("rel:");
  });

  it("opens both the other thing and the source from one line of the relations section (OI-1396)", () => {
    const thing = "0b000000-0000-4000-8000-00000000000b";
    const relation = "0a000000-0000-4000-8000-00000000000a";
    const onSourceClick = vi.fn();
    const onWikiLink = vi.fn();
    const { container } = render(
      <PageView
        page={{
          ...PAGE,
          // as km.synth.render.render_relations writes it
          markdown: `## Relations\n\n### part_of\n- → [[${thing}|Pump Station]] [[rel:${relation}]]`,
        }}
        revisions={REVS}
        onSourceClick={onSourceClick}
        onWikiLink={onWikiLink}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "[source]" }));
    expect(onSourceClick).toHaveBeenCalledWith(`rel:${relation}`);
    fireEvent.click(screen.getByRole("button", { name: "[1]" }));
    expect(onWikiLink).toHaveBeenCalledWith("Pump Station", thing);
    expect(container.textContent).toContain("Pump Station");
    expect(container.textContent).not.toContain(relation);
  });

  it("renders a [[claim:...]] marker as a [claim] button that reports claim:<id>", () => {
    const withClaim = { ...PAGE, markdown: "Pole quote here [[claim:c-abc123]]." };
    const onSourceClick = vi.fn();
    render(<PageView page={withClaim} revisions={REVS} onSourceClick={onSourceClick} />);
    fireEvent.click(screen.getByRole("button", { name: "[claim]" }));
    expect(onSourceClick).toHaveBeenCalledWith("claim:c-abc123");
  });

  it("gives every marker in a repeated run its own button, in order", () => {
    const md = { ...PAGE, markdown: "A [[c:one]] and B [[c:two]] and C [[claim:three]]." };
    const onSourceClick = vi.fn();
    render(<PageView page={md} revisions={REVS} onSourceClick={onSourceClick} />);
    const btns = screen.getAllByRole("button", { name: /^\[(source|claim)\]$/ });
    expect(btns).toHaveLength(3);
    fireEvent.click(btns[1]);
    expect(onSourceClick).toHaveBeenCalledWith("c:two");
  });

  it("a source marker without a handler is still a button and does not throw", () => {
    render(<PageView page={PAGE} revisions={REVS} />);
    fireEvent.click(screen.getByRole("button", { name: "[source]" }));
  });

  it("does not render its own title heading (the route's PageHeader owns the h1) and strips the leading `# Title` line", () => {
    render(<PageView page={PAGE} revisions={REVS} />);
    // The body used to duplicate the title; it must render no heading with the title now.
    expect(screen.queryByRole("heading", { name: "Valve ЗД-25" })).toBeNull();
    // The body's own "## Properties" section heading still renders.
    expect(screen.getByRole("heading", { name: "Properties" })).toBeTruthy();
  });

  it("leaves a [[Foo]] inside a code fence literal — no wiki-link linkification (gate m3)", () => {
    const withFence = {
      ...PAGE,
      markdown: ["Prose with [[Real Link]].", "", "```", "config = [[Foo]]", "```"].join("\n"),
    };
    const onWikiLink = vi.fn();
    render(<PageView page={withFence} revisions={REVS} onWikiLink={onWikiLink} />);
    // The fenced `[[Foo]]` survives verbatim (never rewritten to `Foo [n]`).
    expect(screen.getByText(/config = \[\[Foo\]\]/)).toBeTruthy();
    // The only clickable wiki-link marker is the prose one — the fenced [[Foo]]
    // did NOT consume a link id.
    const markers = screen.getAllByRole("button", { name: /^\[\d+\]$/ });
    expect(markers).toHaveLength(1);
    fireEvent.click(markers[0]);
    expect(onWikiLink).toHaveBeenCalledWith("Real Link", undefined);
  });

  it("renders a bare [[Entity Name]] wiki-link with the name visible plus a clickable [n] that invokes onWikiLink", () => {
    const withLink = { ...PAGE, markdown: "- → [[Other Entity]]" };
    const onWikiLink = vi.fn();
    render(<PageView page={withLink} revisions={REVS} onWikiLink={onWikiLink} />);
    expect(screen.getByText(/Other Entity/)).toBeTruthy();
    const btn = screen.getByRole("button", { name: "[1]" });
    fireEvent.click(btn);
    expect(onWikiLink).toHaveBeenCalledWith("Other Entity", undefined);
  });

  it("two things of one name are two links, each with its own id, and no id is shown", () => {
    const [a, b] = ["0a000000-0000-4000-8000-00000000000a", "0b000000-0000-4000-8000-00000000000b"];
    const md = `### uses\n- → [[${a}|Twin]]\n- ← [[${b}|Twin]]\n- → [[${a}|c:12 | Рама [mk 2]]]`;
    const onWikiLink = vi.fn();
    const { container } = render(
      <PageView page={{ ...PAGE, markdown: md }} revisions={REVS} onWikiLink={onWikiLink} />,
    );
    for (const n of [1, 2, 3]) fireEvent.click(screen.getByRole("button", { name: `[${n}]` }));
    expect(onWikiLink.mock.calls).toEqual([
      ["Twin", a],
      ["Twin", b],
      ["c:12 | Рама [mk 2]", a],
    ]);
    expect(container.textContent).toContain("→ Twin [1]");
    expect(container.textContent).toContain("→ c:12 | Рама [mk 2] [3]");
    expect(container.textContent).not.toContain("0000-4000");
  });
});
