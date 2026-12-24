import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Modal } from "./Modal";

afterEach(cleanup);

describe("Modal", () => {
  it("renders nothing when closed", () => {
    render(
      <Modal open={false} onClose={() => {}} title="Resolve tension">
        body
      </Modal>,
    );
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("renders the title and children when open", () => {
    render(
      <Modal open onClose={() => {}} title="Resolve tension">
        <p>rationale form</p>
      </Modal>,
    );
    const dialog = screen.getByRole("dialog", { name: "Resolve tension" });
    expect(dialog).toBeTruthy();
    expect(screen.getByText("rationale form")).toBeTruthy();
  });

  it("calls onClose when the close button is clicked", () => {
    const onClose = vi.fn();
    render(
      <Modal open onClose={onClose} title="Confirm">
        body
      </Modal>,
    );
    fireEvent.click(screen.getByRole("button", { name: /close/i }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("calls onClose on Escape", () => {
    const onClose = vi.fn();
    render(
      <Modal open onClose={onClose} title="Confirm">
        body
      </Modal>,
    );
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("calls onClose when the backdrop is clicked, not when the panel is clicked", () => {
    const onClose = vi.fn();
    render(
      <Modal open onClose={onClose} title="Confirm">
        <button type="button">inner</button>
      </Modal>,
    );
    fireEvent.click(screen.getByRole("button", { name: "inner" }));
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("modal-backdrop"));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("renders an optional footer", () => {
    render(
      <Modal open onClose={() => {}} title="Confirm" footer={<button type="button">Save</button>}>
        body
      </Modal>,
    );
    expect(screen.getByRole("button", { name: "Save" })).toBeTruthy();
  });

  it("wraps focus to the first focusable when Tab is pressed on the last", () => {
    render(
      <Modal open onClose={() => {}} title="Confirm" footer={<button type="button">Save</button>}>
        <button type="button">first</button>
      </Modal>,
    );
    const last = screen.getByRole("button", { name: "Save" });
    last.focus();
    fireEvent.keyDown(last, { key: "Tab" });
    // The close button (×) is the first focusable element in the panel.
    expect(document.activeElement).toBe(screen.getByRole("button", { name: /close/i }));
  });

  it("wraps focus to the last focusable when Shift+Tab is pressed on the first", () => {
    render(
      <Modal open onClose={() => {}} title="Confirm" footer={<button type="button">Save</button>}>
        <button type="button">inner</button>
      </Modal>,
    );
    const first = screen.getByRole("button", { name: /close/i });
    first.focus();
    fireEvent.keyDown(first, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Save" }));
  });

  it("restores focus to the opener when closed", () => {
    function Harness({ open }: { open: boolean }) {
      return (
        <>
          <button type="button">trigger</button>
          <Modal open={open} onClose={() => {}} title="Confirm">
            body
          </Modal>
        </>
      );
    }
    const { rerender } = render(<Harness open={false} />);
    const trigger = screen.getByRole("button", { name: "trigger" });
    trigger.focus();
    expect(document.activeElement).toBe(trigger);
    rerender(<Harness open />);
    expect(document.activeElement).toBe(screen.getByRole("dialog"));
    rerender(<Harness open={false} />);
    expect(document.activeElement).toBe(trigger);
  });
});
