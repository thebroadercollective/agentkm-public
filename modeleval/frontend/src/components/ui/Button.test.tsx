import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Button } from "./Button";

afterEach(cleanup);

describe("Button", () => {
  it("renders children and responds to click", () => {
    const onClick = vi.fn();
    render(<Button onClick={onClick}>Save</Button>);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("defaults to variant=secondary, type=button", () => {
    render(<Button>Go</Button>);
    const el = screen.getByRole("button", { name: "Go" }) as HTMLButtonElement;
    expect(el.type).toBe("button");
    expect(el.className).toMatch(/secondary/);
  });

  it("applies the primary variant class", () => {
    render(<Button variant="primary">Publish</Button>);
    expect(screen.getByRole("button", { name: "Publish" }).className).toMatch(/primary/);
  });

  it("applies the danger variant class", () => {
    render(<Button variant="danger">Delete</Button>);
    expect(screen.getByRole("button", { name: "Delete" }).className).toMatch(/danger/);
  });

  it("applies the ghost variant class", () => {
    render(<Button variant="ghost">Cancel</Button>);
    expect(screen.getByRole("button", { name: "Cancel" }).className).toMatch(/ghost/);
  });

  it("does not fire onClick while disabled", () => {
    const onClick = vi.fn();
    render(
      <Button disabled onClick={onClick}>
        Save
      </Button>,
    );
    const el = screen.getByRole("button", { name: "Save" }) as HTMLButtonElement;
    expect(el.disabled).toBe(true);
    fireEvent.click(el);
    expect(onClick).not.toHaveBeenCalled();
  });

  it("supports size=sm", () => {
    render(<Button size="sm">Small</Button>);
    expect(screen.getByRole("button", { name: "Small" }).className).toMatch(/sm/);
  });

  it("passes through standard button attributes (type=submit, aria-label)", () => {
    render(
      <Button type="submit" aria-label="Submit the form">
        <span aria-hidden>✓</span>
      </Button>,
    );
    const el = screen.getByRole("button", { name: "Submit the form" }) as HTMLButtonElement;
    expect(el.type).toBe("submit");
  });
});
