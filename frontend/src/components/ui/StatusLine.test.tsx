import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { StatusLine } from "./StatusLine";

afterEach(cleanup);

describe("StatusLine", () => {
  it("renders the message with role=status for tone=ok", () => {
    render(<StatusLine tone="ok">Saved.</StatusLine>);
    expect(screen.getByRole("status").textContent).toBe("Saved.");
  });

  it("renders with role=alert for tone=error so it is announced", () => {
    render(<StatusLine tone="error">Save failed: network error.</StatusLine>);
    expect(screen.getByRole("alert").textContent).toBe("Save failed: network error.");
  });

  it("defaults to tone=info", () => {
    render(<StatusLine>Loading…</StatusLine>);
    expect(screen.getByRole("status").className).toMatch(/info/);
  });
});
