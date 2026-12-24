import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { Badge } from "./Badge";

afterEach(cleanup);

describe("Badge", () => {
  it("renders its label", () => {
    render(<Badge tone="warn">open</Badge>);
    expect(screen.getByText("open")).toBeTruthy();
  });

  it("defaults to tone=neutral", () => {
    render(<Badge>draft</Badge>);
    expect(screen.getByText("draft").className).toMatch(/neutral/);
  });

  it.each(["neutral", "accent", "ok", "warn", "error"] as const)(
    "applies the %s tone class",
    (tone) => {
      render(<Badge tone={tone}>x</Badge>);
      expect(screen.getAllByText("x").at(-1)!.className).toMatch(new RegExp(tone));
    },
  );
});
