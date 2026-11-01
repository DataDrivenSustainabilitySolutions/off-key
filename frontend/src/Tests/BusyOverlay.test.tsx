import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { BusyArea, type BusyState } from "@/components/BusyOverlay";

const area = (state?: BusyState) => <BusyArea state={state}><p>Content</p><button type="button">Edit</button></BusyArea>;

describe("busy overlay", () => {
  it("covers an area without moving its content, and locks it until the work ends", () => {
    const view = render(area({ label: "Saving catalogue" }));
    const content = screen.getByText("Content");
    expect(content.parentElement!.getAttribute("aria-busy")).toBe("true");
    expect(content.hasAttribute("inert")).toBe(true);
    expect(screen.getByRole("button", { name: "Edit" }).hasAttribute("inert")).toBe(true);
    expect(screen.getByRole("status").textContent).toBe("Saving catalogue");
    view.rerender(area());
    expect(screen.getByText("Content").parentElement).toBe(content.parentElement);
    expect(content.hasAttribute("inert")).toBe(false);
    expect(content.parentElement!.hasAttribute("aria-busy")).toBe(false);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("shows a known share as a bar and a sequence as steps", () => {
    const view = render(area({ label: "Testing", progress: 42.4, progressLabel: "Test progress" }));
    expect(screen.getByRole("progressbar", { name: "Test progress" }).getAttribute("aria-valuenow")).toBe("42");
    view.rerender(area({ label: "Starting monitoring", steps: { labels: ["Check", "Start", "Connect"], current: 1 } }));
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(screen.getByRole("listitem", { current: "step" }).textContent).toBe("Start");
  });

  it("states a failure as an alert that keeps the way back, and is no longer busy", () => {
    render(area({ label: "Monitoring could not start", tone: "error", detail: "The detector stopped.",
      actions: <button type="button">Back to setup</button> }));
    expect(screen.getByRole("alert").textContent).toBe("Monitoring could not startThe detector stopped.");
    expect(screen.getByRole("button", { name: "Back to setup" }).hasAttribute("inert")).toBe(false);
    expect(screen.getByText("Content").parentElement!.hasAttribute("aria-busy")).toBe(false);
    expect(screen.getByText("Content").hasAttribute("inert")).toBe(true);
  });
});
