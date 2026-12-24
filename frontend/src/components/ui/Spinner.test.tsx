import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { Spinner } from "./Spinner";

afterEach(cleanup);

describe("Spinner", () => {
  it("renders with an accessible loading label", () => {
    render(<Spinner />);
    expect(screen.getByRole("status", { name: "Loading" })).toBeTruthy();
  });

  it("accepts a custom label", () => {
    render(<Spinner label="Loading tensions…" />);
    expect(screen.getByRole("status", { name: "Loading tensions…" })).toBeTruthy();
  });

  it("supports size=sm", () => {
    render(<Spinner size="sm" />);
    expect(screen.getByRole("status").className).toMatch(/sm/);
  });
});
