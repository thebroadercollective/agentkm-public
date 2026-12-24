import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { FilterBar } from "./FilterBar";
import { Select } from "./Select";

afterEach(cleanup);

describe("FilterBar", () => {
  it("lays out arbitrary filter controls together", () => {
    render(
      <FilterBar>
        <Select label="Type" value="" options={[{ value: "", label: "All" }]} onChange={() => {}} />
      </FilterBar>,
    );
    expect(screen.getByLabelText("Type")).toBeTruthy();
  });

  it("renders an optional clear-filters action", () => {
    const onClear = vi.fn();
    render(
      <FilterBar onClear={onClear}>
        <span>filters</span>
      </FilterBar>,
    );
    fireEvent.click(screen.getByRole("button", { name: /clear/i }));
    expect(onClear).toHaveBeenCalledTimes(1);
  });

  it("omits the clear action when onClear is not given", () => {
    render(
      <FilterBar>
        <span>filters</span>
      </FilterBar>,
    );
    expect(screen.queryByRole("button", { name: /clear/i })).toBeNull();
  });
});
