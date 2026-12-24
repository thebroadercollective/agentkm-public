import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Select } from "./Select";

afterEach(cleanup);

const options = [
  { value: "", label: "All types" },
  { value: "value_conflict", label: "Value conflict" },
  { value: "definition_conflict", label: "Definition conflict" },
];

describe("Select", () => {
  it("renders a labeled select with the given options", () => {
    render(<Select label="Type" value="" options={options} onChange={() => {}} />);
    const el = screen.getByLabelText("Type") as HTMLSelectElement;
    expect(el.options).toHaveLength(3);
  });

  it("calls onChange with the selected value", () => {
    const onChange = vi.fn();
    render(<Select label="Type" value="" options={options} onChange={onChange} />);
    fireEvent.change(screen.getByLabelText("Type"), { target: { value: "value_conflict" } });
    expect(onChange).toHaveBeenCalledWith("value_conflict");
  });

  it("reflects the controlled value", () => {
    render(
      <Select label="Type" value="definition_conflict" options={options} onChange={() => {}} />,
    );
    const el = screen.getByLabelText("Type") as HTMLSelectElement;
    expect(el.value).toBe("definition_conflict");
  });
});
