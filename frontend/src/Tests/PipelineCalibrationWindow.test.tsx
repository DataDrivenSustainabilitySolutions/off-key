import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import {
  automaticWindow, minimumWindow, rateForWindow, windowTerms, withAutomaticWindow, type WindowRule,
} from "@/features/pipelines/calibrationWindow";
import { CalibrationLengthSetting } from "@/features/pipelines/CalibrationLengthSetting";
import { normalizeDefinition, type PipelineNode } from "@/features/pipelines/contracts";
import type { GraphDocument } from "@/features/pipelines/model";
import { catalogStep } from "./support/fixtures/pipelines";
import generated from "./support/fixtures/calibrationWindows.generated.json?raw";

type Case = {
  method: string; alpha: number; detectors: number; fusion: string; consecutive: number;
  minimum: number; automatic: number;
};

const components = [
  "source.aligned", "detector:aberrant_moving_mad", "detector:pyod_iforest",
  "calibrate.split", "calibrate.aci", "calibrate.spot", "calibrate.fixed_split",
  "policy.exceedance", "policy.quantile",
].map(catalogStep);
const rule = (method: string) => catalogStep(`calibrate.${method}`).calibration_window as WindowRule;

/** input → detector → calibration → exceedance rule, sized as the design says. */
const design = (
  calibration: Partial<PipelineNode> = {}, consecutive = 1,
  settings: { calibration_window_size?: number; calibration_window_automatic?: boolean } = {},
): GraphDocument => ({
  definition: normalizeDefinition({
    input_slots: [{ id: "value", label: "Value" }],
    nodes: [
      { id: "input", kind: "source", component: "source.aligned" },
      { id: "detector", kind: "detector", component: "detector:aberrant_moving_mad" },
      { id: "calibrate", kind: "calibration", component: "calibrate.split", params: { alpha: 0.01 }, ...calibration },
      { id: "policy", kind: "policy", component: "policy.exceedance", params: { consecutive } },
    ],
    edges: [
      { source: "input", target: "detector", order: 0 },
      { source: "detector", target: "calibrate", order: 0 },
      { source: "calibrate", target: "policy", order: 0 },
    ],
    settings: { training_window_size: 1200, calibration_window_size: 360, seed: 42, ...settings },
  }),
  layout: { nodes: {} },
});
const settingsOf = (document: GraphDocument) => document.definition.settings;

describe("the calibration window a design needs", () => {
  it("is counted as the compiler counts it", () => {
    const cases = JSON.parse(generated) as Case[];
    expect(cases.length).toBeGreaterThan(100);
    for (const { method, minimum, automatic, ...terms } of cases) {
      const sized = { rule: rule(method), ...terms };
      expect([method, minimumWindow(sized), automaticWindow(sized)]).toEqual([method, minimum, automatic]);
    }
  });

  it("follows the alarm rate where the design sizes it automatically", () => {
    const automatic = design({}, 1, { calibration_window_automatic: true });
    expect(settingsOf(withAutomaticWindow(automatic, components)).calibration_window_size).toBe(499);
    // One in 3,600 asks for five scores above the boundary: 18,000 scores.
    const hourly = design({ params: { alpha: 1 / 3600 } }, 1, { calibration_window_automatic: true });
    expect(settingsOf(withAutomaticWindow(hourly, components)).calibration_window_size).toBe(17_999);
    // A window set by hand, or one no alarm rate sizes, stays as it is.
    const manual = design();
    expect(withAutomaticWindow(manual, components)).toBe(manual);
    const frozen = design({ component: "calibrate.fixed_split", params: {} }, 1, { calibration_window_automatic: true });
    expect(windowTerms(frozen.definition, components)).toBeUndefined();
    expect(withAutomaticWindow(frozen, components)).toBe(frozen);
  });

  it("allows the fewest scores above the boundary that a window holds", () => {
    const terms = windowTerms(design().definition, components)!;
    expect(rateForWindow(terms, 199)).toBeCloseTo(0.01, 12);
    expect(minimumWindow({ ...terms, alpha: rateForWindow(terms, 359) })).toBeLessThanOrEqual(359);
    const run = windowTerms(design({}, 8).definition, components)!;
    expect(rateForWindow(run, 400)).toBeCloseTo(0.02, 12);
  });
});

describe("the calibration setting", () => {
  function Setting({ start, interval }: { start: GraphDocument; interval?: number }) {
    const [document, setDocument] = useState(start);
    return <>
      <CalibrationLengthSetting document={document} components={components} interval={interval}
        readOnly={false} onChange={(next) => setDocument(withAutomaticWindow(next, components))} />
      <output aria-label="window">{settingsOf(document).calibration_window_size}</output>
      <output aria-label="alpha">{String(document.definition.nodes.find((node) => node.id === "calibrate")!.params.alpha)}</output>
    </>;
  }
  const window = () => screen.getByRole("status", { name: "window" }).textContent;
  const mode = () => screen.getByRole<HTMLSelectElement>("combobox", { name: "Calibration" });

  it("says how long an automatic window takes", () => {
    render(<Setting start={design({ params: { alpha: 1 / 3600 } }, 1,
      { calibration_window_automatic: true, calibration_window_size: 17_999 })} interval={1} />);
    expect(mode().value).toBe("automatic");
    expect(screen.getByText("5 h (17,999 observations)")).toBeTruthy();
    expect(screen.getByText(/It needs at least 2 h \(7,199 observations\)/)).toBeTruthy();
    expect(screen.queryByRole("spinbutton")).toBeNull();
  });

  it("offers a longer window or a looser rate where a custom one is too short", () => {
    render(<Setting start={design({ params: { alpha: 1 / 3600 } })} interval={1} />);
    expect(mode().value).toBe("custom");
    expect(screen.getByRole<HTMLInputElement>("spinbutton", { name: "Calibration observations" }).value).toBe("360");
    expect(screen.getByText(/1 per hour needs at least 2 h \(7,199 observations\) of calibration; 6 min \(360 observations\) are set/))
      .toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Allow 20 per hour instead" }));
    expect(Number(screen.getByRole("status", { name: "alpha" }).textContent)).toBeCloseTo(2 / 361, 6);
    expect(screen.queryByRole("button", { name: /^Use / })).toBeNull();
  });

  it("lengthens a custom window to the minimum, or hands it to the alarm rate", () => {
    render(<Setting start={design({ params: { alpha: 1 / 3600 } })} interval={1} />);
    fireEvent.click(screen.getByRole("button", { name: "Use 2 h" }));
    expect(window()).toBe("7199");
    fireEvent.change(mode(), { target: { value: "automatic" } });
    expect(window()).toBe("17999");
  });

  it("is absent where no alarm rate sizes the window", () => {
    const { container } = render(<Setting start={design({ component: "calibrate.fixed_split", params: {} })} />);
    expect(container.querySelector(".pl-calibration-length")).toBeNull();
  });
});
