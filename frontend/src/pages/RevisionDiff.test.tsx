import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { RevisionDiff, type DiffView } from "./RevisionDiff";

afterEach(cleanup);

const DIFF: DiffView = {
  page_id: "p1",
  from_rev: 1,
  to_rev: 2,
  hunks: [
    { tag: "equal", a_start: 0, b_start: 0, a: ["# Foo"], b: ["# Foo"] },
    { tag: "replace", a_start: 1, b_start: 1, a: ["line a"], b: ["line a changed"] },
    { tag: "insert", a_start: 2, b_start: 2, a: [], b: ["line c"] },
  ],
};

describe("RevisionDiff", () => {
  it("renders both revision headers side by side", () => {
    render(<RevisionDiff diff={DIFF} />);
    expect(screen.getByText("rev 1")).toBeTruthy();
    expect(screen.getByText("rev 2")).toBeTruthy();
  });

  it("shows the replaced line on both sides and the inserted line on the b-side", () => {
    render(<RevisionDiff diff={DIFF} />);
    expect(screen.getByText("line a")).toBeTruthy();
    expect(screen.getByText("line a changed")).toBeTruthy();
    expect(screen.getByText("line c")).toBeTruthy();
  });

  it("shows an explicit empty state when the two revisions are identical", () => {
    const identical: DiffView = {
      page_id: "p1",
      from_rev: 3,
      to_rev: 4,
      hunks: [{ tag: "equal", a_start: 0, b_start: 0, a: ["# Foo"], b: ["# Foo"] }],
    };
    render(<RevisionDiff diff={identical} />);
    expect(screen.getByText("No differences")).toBeTruthy();
  });
});
