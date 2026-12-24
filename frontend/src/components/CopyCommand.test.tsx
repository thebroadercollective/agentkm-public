import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CopyCommand } from "./CopyCommand";

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function stubClipboard(writeText: (t: string) => Promise<void>) {
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
}

describe("CopyCommand", () => {
  it("renders the command verbatim, with label and undo", () => {
    render(
      <CopyCommand
        label="Quarantine the document"
        command="km quarantine doc --doc-id d-1"
        undo="km quarantine release --doc-id d-1"
      />,
    );
    expect(screen.getByTestId("copy-command").textContent).toBe("km quarantine doc --doc-id d-1");
    expect(screen.getByText("Quarantine the document")).toBeTruthy();
    expect(screen.getByText("km quarantine release --doc-id d-1")).toBeTruthy();
  });

  // The ruling (D-IMPL-200 r5) in test form: the ONLY affordance is Copy. If a
  // button that performs the lever ever appears, this fails.
  it("exposes copy as the only control — never an action button", () => {
    render(<CopyCommand label="Dark the gate" command="km adjudicate gate --dark" />);
    const buttons = screen.getAllByRole("button");
    expect(buttons).toHaveLength(1);
    expect(buttons[0].getAttribute("aria-label")).toBe("Copy command: km adjudicate gate --dark");
  });

  it("copies the command text to the clipboard", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    render(<CopyCommand command="km health" />);
    fireEvent.click(screen.getByRole("button"));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("km health"));
    await screen.findByText("Copied");
  });

  it("stays usable when the clipboard is unavailable", async () => {
    Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
    render(<CopyCommand command="km health" />);
    fireEvent.click(screen.getByRole("button"));
    // No throw, no false "Copied", and the text is still on screen to select.
    await waitFor(() => expect(screen.getByRole("button").textContent).toBe("Copy"));
    expect(screen.getByTestId("copy-command").textContent).toBe("km health");
  });
});
