import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Tabs } from "./Tabs";

afterEach(cleanup);

const tabs = [
  { id: "quarantine", label: "Quarantine" },
  { id: "jobs", label: "Jobs" },
  { id: "eval", label: "Eval" },
];

describe("Tabs", () => {
  it("renders a tablist with one tab per entry", () => {
    render(<Tabs tabs={tabs} activeId="jobs" onChange={() => {}} />);
    expect(screen.getByRole("tablist")).toBeTruthy();
    expect(screen.getAllByRole("tab")).toHaveLength(3);
  });

  it("marks the active tab aria-selected and the rest not", () => {
    render(<Tabs tabs={tabs} activeId="jobs" onChange={() => {}} />);
    const jobsTab = screen.getByRole("tab", { name: "Jobs" });
    const evalTab = screen.getByRole("tab", { name: "Eval" });
    expect(jobsTab.getAttribute("aria-selected")).toBe("true");
    expect(evalTab.getAttribute("aria-selected")).toBe("false");
  });

  it("calls onChange with the clicked tab id", () => {
    const onChange = vi.fn();
    render(<Tabs tabs={tabs} activeId="jobs" onChange={onChange} />);
    fireEvent.click(screen.getByRole("tab", { name: "Eval" }));
    expect(onChange).toHaveBeenCalledWith("eval");
  });

  it("navigates with ArrowRight/ArrowLeft and wraps", () => {
    const onChange = vi.fn();
    render(<Tabs tabs={tabs} activeId="eval" onChange={onChange} />);
    const evalTab = screen.getByRole("tab", { name: "Eval" });
    fireEvent.keyDown(evalTab, { key: "ArrowRight" });
    expect(onChange).toHaveBeenCalledWith("quarantine");
    fireEvent.keyDown(evalTab, { key: "ArrowLeft" });
    expect(onChange).toHaveBeenCalledWith("jobs");
  });
});
