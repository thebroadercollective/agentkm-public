import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Table } from "./Table";

afterEach(cleanup);

interface Row {
  id: string;
  ttype: string;
  impact: number;
}

const rows: Row[] = [
  { id: "t1", ttype: "value_conflict", impact: 0.91 },
  { id: "t2", ttype: "definition_conflict", impact: 0.42 },
];

const columns = [
  { key: "ttype", header: "type" },
  {
    key: "impact",
    header: "impact",
    align: "right" as const,
    render: (r: Row) => r.impact.toFixed(2),
  },
];

describe("Table", () => {
  it("renders a header row and one row per item", () => {
    render(<Table columns={columns} rows={rows} rowKey={(r) => r.id} caption="Tensions" />);
    expect(screen.getByText("type")).toBeTruthy();
    expect(screen.getByText("impact")).toBeTruthy();
    expect(screen.getByText("value_conflict")).toBeTruthy();
    expect(screen.getByText("0.91")).toBeTruthy();
  });

  it("shows the empty message when rows is empty", () => {
    render(
      <Table columns={columns} rows={[]} rowKey={(r) => r.id} emptyMessage="No tensions match." />,
    );
    expect(screen.getByText("No tensions match.")).toBeTruthy();
  });

  it("calls onRowClick with the row when a row is activated", () => {
    const onRowClick = vi.fn();
    render(<Table columns={columns} rows={rows} rowKey={(r) => r.id} onRowClick={onRowClick} />);
    fireEvent.click(screen.getByText("value_conflict"));
    expect(onRowClick).toHaveBeenCalledWith(rows[0]);
  });
});
