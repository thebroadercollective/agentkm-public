import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { Card } from "./Card";

afterEach(cleanup);

describe("Card", () => {
  it("renders children inside a surface container", () => {
    render(
      <Card>
        <p>body text</p>
      </Card>,
    );
    expect(screen.getByText("body text")).toBeTruthy();
  });

  it("forwards className and standard div attributes", () => {
    render(
      <Card className="extra" aria-label="widget">
        content
      </Card>,
    );
    const el = screen.getByLabelText("widget");
    expect(el.className).toMatch(/extra/);
  });

  it("supports padding=none for edge-to-edge content (e.g. a Table)", () => {
    render(
      <Card padding="none" aria-label="flush">
        content
      </Card>,
    );
    expect(screen.getByLabelText("flush").className).toMatch(/none/);
  });
});
