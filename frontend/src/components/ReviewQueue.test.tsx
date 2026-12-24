import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ReviewQueue, summarize, type QueueItem } from "./ReviewQueue";

afterEach(cleanup);

const ITEMS: QueueItem[] = [
  {
    item_id: "i1",
    kind: "entity_merge",
    ref: { left_entity_id: "aaaaaaaa-1111", right_entity_id: "bbbbbbbb-2222", score: 0.78 },
    impact: 4.2,
    status: "open",
  },
  {
    item_id: "i2",
    kind: "attribute_proposal",
    ref: { surface: "pressure", value_type_guess: "quantity" },
    impact: 1.1,
    status: "open",
  },
];

const PAGE_DIFF_ITEM: QueueItem = {
  item_id: "i3",
  kind: "page_diff",
  ref: { basis: "diff_gate", page_id: "pppppppp-3333", claim_set_hash: "h1", topic_slug: null },
  impact: 2.5,
  status: "open",
};

describe("ReviewQueue", () => {
  it("renders one row per item with impact and kind", () => {
    render(
      <ReviewQueue items={ITEMS} cursor={0} selected={[]} onFocus={vi.fn()} onToggle={vi.fn()} />,
    );
    expect(screen.getByText("entity_merge")).toBeTruthy();
    expect(screen.getByText("attribute_proposal")).toBeTruthy();
    expect(screen.getByText("4.20")).toBeTruthy();
  });

  it("marks the focused row aria-selected", () => {
    render(
      <ReviewQueue items={ITEMS} cursor={1} selected={[]} onFocus={vi.fn()} onToggle={vi.fn()} />,
    );
    const rows = screen.getAllByRole("row").filter((r) => r.getAttribute("aria-selected") !== null);
    expect(rows[1].getAttribute("aria-selected")).toBe("true");
    expect(rows[0].getAttribute("aria-selected")).toBe("false");
  });

  it("checkbox toggles without triggering row focus", () => {
    const onToggle = vi.fn();
    const onFocus = vi.fn();
    render(
      <ReviewQueue items={ITEMS} cursor={0} selected={[]} onFocus={onFocus} onToggle={onToggle} />,
    );
    fireEvent.click(screen.getByLabelText("select i1"));
    expect(onToggle).toHaveBeenCalledWith("i1");
    expect(onFocus).not.toHaveBeenCalled();
  });

  it("clicking a row focuses it", () => {
    const onFocus = vi.fn();
    render(
      <ReviewQueue items={ITEMS} cursor={0} selected={[]} onFocus={onFocus} onToggle={vi.fn()} />,
    );
    fireEvent.click(screen.getByText("attribute_proposal"));
    expect(onFocus).toHaveBeenCalledWith(1);
  });

  it("empty list shows a placeholder", () => {
    render(
      <ReviewQueue items={[]} cursor={-1} selected={[]} onFocus={vi.fn()} onToggle={vi.fn()} />,
    );
    expect(screen.getByText(/No open items/)).toBeTruthy();
  });

  it("renders a page_diff row with a disabled, unchecked checkbox", () => {
    render(
      <ReviewQueue
        items={[...ITEMS, PAGE_DIFF_ITEM]}
        cursor={0}
        selected={[]}
        onFocus={vi.fn()}
        onToggle={vi.fn()}
      />,
    );
    expect(screen.getByText("page_diff")).toBeTruthy();
    const checkbox = screen.getByLabelText("select i3") as HTMLInputElement;
    expect(checkbox.disabled).toBe(true);
  });

  it("clicking the disabled page_diff checkbox never calls onToggle", () => {
    const onToggle = vi.fn();
    render(
      <ReviewQueue
        items={[...ITEMS, PAGE_DIFF_ITEM]}
        cursor={0}
        selected={[]}
        onFocus={vi.fn()}
        onToggle={onToggle}
      />,
    );
    fireEvent.click(screen.getByLabelText("select i3"));
    expect(onToggle).not.toHaveBeenCalled();
  });
});

const ATTR_MERGE_ITEM: QueueItem = {
  item_id: "i4",
  kind: "attribute_merge",
  ref: {
    winner_name: "potency vs VX",
    loser_name: "potency_vs_VX",
    similarity: 1,
    arm: "trigram",
    direction: "arbitrary_id_order",
  },
  impact: 1,
  status: "open",
};

describe("ReviewQueue - attribute_merge (OI-130)", () => {
  it("renders an attribute_merge row with a disabled checkbox (barred from batch)", () => {
    render(
      <ReviewQueue
        items={[...ITEMS, ATTR_MERGE_ITEM]}
        cursor={0}
        selected={[]}
        onFocus={vi.fn()}
        onToggle={vi.fn()}
      />,
    );
    expect(screen.getByText("attribute_merge")).toBeTruthy();
    const checkbox = screen.getByLabelText("select i4") as HTMLInputElement;
    expect(checkbox.disabled).toBe(true);
  });

  it("clicking the disabled attribute_merge checkbox never calls onToggle", () => {
    const onToggle = vi.fn();
    render(
      <ReviewQueue
        items={[...ITEMS, ATTR_MERGE_ITEM]}
        cursor={0}
        selected={[]}
        onFocus={vi.fn()}
        onToggle={onToggle}
      />,
    );
    fireEvent.click(screen.getByLabelText("select i4"));
    expect(onToggle).not.toHaveBeenCalled();
  });
});

describe("summarize", () => {
  it("summarizes attribute_merge with BOTH names, not ids (the OI-172 trap is only visible in the surfaces)", () => {
    const text = summarize(ATTR_MERGE_ITEM);
    expect(text).toMatch(/potency vs VX/);
    expect(text).toMatch(/potency_vs_VX/);
    expect(text).toMatch(/trigram/);
  });
  it("summarizes each kind", () => {
    expect(summarize(ITEMS[0])).toMatch(/merge/);
    expect(summarize(ITEMS[1])).toMatch(/pressure/);
  });

  it("summarizes page_diff with its basis and target", () => {
    expect(summarize(PAGE_DIFF_ITEM)).toMatch(/page_diff/);
    expect(summarize(PAGE_DIFF_ITEM)).toMatch(/diff-gate/);
    expect(summarize(PAGE_DIFF_ITEM)).toMatch(/entity page/);

    const lintItem: QueueItem = {
      ...PAGE_DIFF_ITEM,
      item_id: "i4",
      ref: { basis: "lint", page_id: "pppppppp-4444", claim_set_hash: "h2", topic_slug: "seals" },
    };
    expect(summarize(lintItem)).toMatch(/citation-lint failure/);
    expect(summarize(lintItem)).toMatch(/topic "seals"/);
  });

  // OI-94: every NON-lint basis used to render as "diff-gate flag".
  it("summarizes an overview_degraded page_diff distinctly, not as a diff-gate flag", () => {
    const overflowItem: QueueItem = {
      ...PAGE_DIFF_ITEM,
      item_id: "i5",
      ref: {
        basis: "overview_degraded",
        page_id: "pppppppp-5555",
        claim_set_hash: "h3",
        topic_slug: "pumps",
      },
    };
    expect(summarize(overflowItem)).toMatch(/overview-degraded/);
    expect(summarize(overflowItem)).not.toMatch(/diff-gate/);
    expect(summarize(overflowItem)).toMatch(/topic "pumps"/);
  });

  it("summarizes an unknown page_diff basis as unrecognized, not as a diff-gate flag", () => {
    const oddItem: QueueItem = {
      ...PAGE_DIFF_ITEM,
      item_id: "i6",
      ref: {
        basis: "future_basis",
        page_id: "pppppppp-6666",
        claim_set_hash: "h4",
        topic_slug: null,
      },
    };
    expect(summarize(oddItem)).toMatch(/unrecognized basis/);
    expect(summarize(oddItem)).not.toMatch(/diff-gate/);
  });
});
