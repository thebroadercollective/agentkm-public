// Tests for the primitives added in session 138 L-S: Drawer, IconButton,
// Segmented, Tooltip, PageHeader, Kbd, Icon.
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Drawer } from "./Drawer";
import { Icon } from "./Icon";
import { IconButton } from "./IconButton";
import { Kbd } from "./Kbd";
import { PageHeader } from "./PageHeader";
import { Segmented } from "./Segmented";
import { Tooltip } from "./Tooltip";

afterEach(cleanup);

describe("Drawer", () => {
  it("renders nothing when closed", () => {
    render(
      <Drawer open={false} onClose={() => {}} title="Sources">
        body
      </Drawer>,
    );
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("is a labelled modal dialog with a subtitle, and takes focus", () => {
    render(
      <Drawer open onClose={() => {}} title="Sources" subtitle="Manual, page 3">
        body
      </Drawer>,
    );
    const dlg = screen.getByRole("dialog", { name: "Sources" });
    expect(dlg.getAttribute("aria-modal")).toBe("true");
    expect(screen.getByText("Manual, page 3")).toBeTruthy();
    expect(document.activeElement).toBe(dlg);
  });

  it("closes on Escape, on the close button and on the backdrop, not on a panel click", () => {
    const onClose = vi.fn();
    render(
      <Drawer open onClose={onClose} title="Sources">
        <p>body</p>
      </Drawer>,
    );
    fireEvent.click(screen.getByText("body"));
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(screen.getByTestId("drawer-backdrop"));
    expect(onClose).toHaveBeenCalledTimes(3);
  });

  it("returns focus to the opener on close", () => {
    function Harness() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <button onClick={() => setOpen(true)}>open</button>
          <Drawer open={open} onClose={() => setOpen(false)} title="Sources">
            body
          </Drawer>
        </>
      );
    }
    render(<Harness />);
    const opener = screen.getByRole("button", { name: "open" });
    opener.focus();
    fireEvent.click(opener);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(document.activeElement).toBe(opener);
  });
});

describe("IconButton", () => {
  it("exposes its label as the accessible name and title", () => {
    const onClick = vi.fn();
    render(<IconButton icon="copy" label="Copy answer" onClick={onClick} />);
    const btn = screen.getByRole("button", { name: "Copy answer" });
    expect(btn.getAttribute("title")).toBe("Copy answer");
    expect(btn.getAttribute("type")).toBe("button");
    expect(btn.querySelector("svg")?.getAttribute("aria-hidden")).toBe("true");
    fireEvent.click(btn);
    expect(onClick).toHaveBeenCalled();
  });
});

describe("Segmented", () => {
  function Harness() {
    const [v, setV] = useState("week");
    return (
      <Segmented
        aria-label="Window"
        value={v}
        onChange={setV}
        options={[
          { value: "day", label: "Day" },
          { value: "week", label: "Week" },
          { value: "month", label: "Month" },
        ]}
      />
    );
  }

  it("is a radio group with one checked, focusable option", () => {
    render(<Harness />);
    expect(screen.getByRole("radiogroup", { name: "Window" })).toBeTruthy();
    const week = screen.getByRole("radio", { name: "Week" });
    expect(week.getAttribute("aria-checked")).toBe("true");
    expect(week.tabIndex).toBe(0);
    expect(screen.getByRole("radio", { name: "Day" }).tabIndex).toBe(-1);
  });

  it("changes on click and on arrow keys (wrapping)", () => {
    render(<Harness />);
    fireEvent.click(screen.getByRole("radio", { name: "Day" }));
    expect(screen.getByRole("radio", { name: "Day" }).getAttribute("aria-checked")).toBe("true");
    fireEvent.keyDown(screen.getByRole("radio", { name: "Day" }), { key: "ArrowLeft" });
    expect(screen.getByRole("radio", { name: "Month" }).getAttribute("aria-checked")).toBe("true");
    fireEvent.keyDown(screen.getByRole("radio", { name: "Month" }), { key: "ArrowRight" });
    expect(screen.getByRole("radio", { name: "Day" }).getAttribute("aria-checked")).toBe("true");
  });
});

describe("Tooltip", () => {
  it("links the tooltip to its trigger with aria-describedby", () => {
    render(
      <Tooltip content="Copies the answer">
        <button>Copy</button>
      </Tooltip>,
    );
    const tip = screen.getByRole("tooltip");
    expect(tip.textContent).toBe("Copies the answer");
    expect(screen.getByRole("button", { name: "Copy" }).getAttribute("aria-describedby")).toBe(
      tip.id,
    );
  });
});

describe("PageHeader", () => {
  it("renders an h1 title, a description, actions and an extra row", () => {
    render(
      <PageHeader
        title="Inspector"
        description="Why retrieval chose what it chose."
        actions={<button>Open</button>}
      >
        <span>tabs here</span>
      </PageHeader>,
    );
    expect(screen.getByRole("heading", { level: 1, name: "Inspector" })).toBeTruthy();
    expect(screen.getByText("Why retrieval chose what it chose.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Open" })).toBeTruthy();
    expect(screen.getByText("tabs here")).toBeTruthy();
  });
});

describe("Kbd and Icon", () => {
  it("renders a kbd element", () => {
    render(<Kbd>Enter</Kbd>);
    expect(screen.getByText("Enter").tagName).toBe("KBD");
  });

  it("is decorative by default and labelled when given a title", () => {
    const { container } = render(
      <>
        <Icon name="ask" />
        <Icon name="check" title="Verified" />
      </>,
    );
    const svgs = container.querySelectorAll("svg");
    expect(svgs[0].getAttribute("aria-hidden")).toBe("true");
    expect(screen.getByRole("img", { name: "Verified" })).toBeTruthy();
  });
});
