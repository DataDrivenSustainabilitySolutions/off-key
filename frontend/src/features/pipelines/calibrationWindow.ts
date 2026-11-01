import { fieldDefaults } from "@/components/parameter-editor/types";
import type { PipelineComponent, PipelineDefinition } from "./contracts";
import type { GraphDocument } from "./model";
import { componentFor } from "./semantics";

/** How an adapting method uses its calibration window, as the catalog says. */
export type WindowRule = NonNullable<PipelineComponent["calibration_window"]>;

/** Scores above the boundary that an automatic window holds. */
export const AUTOMATIC_ABOVE = 5;
/** Scores an extreme-value method fits its tail from. */
const TAIL_FIT_SCORES = 50;
const MAX_WINDOW = 1_000_000;

export type WindowTerms = {
  rule: WindowRule;
  alpha: number;
  detectors: number;
  fusion: string;
  consecutive: number;
};

const reach = ({ detectors, fusion }: WindowTerms) => detectors > 1 && fusion === "max" ? detectors : 1;

/** The calibration observations a boundary at this alarm rate needs, as the compiler counts them:
 * enough that the boundary is not the largest score of the window, and that the window lets as
 * many scores lie above it as an alarm takes in a row. */
export function minimumWindow(terms: WindowTerms) {
  const { rule, alpha, detectors, consecutive } = terms;
  const needed = Math.max(Math.ceil(2 * reach(terms) / alpha - 1e-9) - 1, 1);
  let base = detectors > 1 || rule === "quantile" ? needed : rule === "tail" ? Math.min(needed, TAIL_FIT_SCORES) : 1;
  if (consecutive > 1) base = Math.max(base, Math.ceil(consecutive / alpha - 1e-9));
  return base;
}

/** The window an automatic setting chooses: about five scores above the boundary, never below the minimum. */
export function automaticWindow(terms: WindowTerms) {
  const minimum = minimumWindow(terms);
  if (terms.detectors === 1 && terms.rule === "tail") return Math.max(minimum, TAIL_FIT_SCORES);
  const above = Math.ceil(AUTOMATIC_ABOVE * reach(terms) / terms.alpha - 1e-9) - 1;
  return Math.min(Math.max(minimum, above), MAX_WINDOW);
}

/** What sizes a design's calibration window, where an alarm rate on an adapting step does. */
export function windowTerms(definition: PipelineDefinition, components: PipelineComponent[]): WindowTerms | undefined {
  const calibration = definition.nodes.find((node) => node.kind === "calibration");
  const policy = definition.nodes.find((node) => node.kind === "policy");
  const component = componentFor(calibration, components);
  const rule = component?.calibration_window;
  if (!calibration || !policy || !rule) return undefined;
  const params = { ...fieldDefaults(component.fields), ...calibration.params };
  const alpha = params.alpha;
  if (typeof alpha !== "number" || !(alpha > 0 && alpha < 1)) return undefined;
  const consecutive = policy.component === "policy.exceedance" ? policy.params.consecutive : 1;
  return {
    rule,
    alpha,
    detectors: definition.nodes.filter((node) => node.kind === "detector").length,
    fusion: typeof params.fusion === "string" ? params.fusion : "max",
    consecutive: typeof consecutive === "number" && consecutive > 0 ? consecutive : 1,
  };
}

/** The design with its calibration window sized from the alarm rate, where it asks for that. */
export function withAutomaticWindow(document: GraphDocument, components: PipelineComponent[]): GraphDocument {
  const { settings } = document.definition;
  if (!settings.calibration_window_automatic) return document;
  const terms = windowTerms(document.definition, components);
  if (!terms) return document;
  const size = automaticWindow(terms);
  if (size === settings.calibration_window_size) return document;
  return { ...document, definition: { ...document.definition, settings: { ...settings, calibration_window_size: size } } };
}

/** The fewest scores above the boundary a window of this size allows, as an alarm rate. */
export function rateForWindow(terms: WindowTerms, window: number) {
  const fromTop = terms.rule === "start" && terms.detectors === 1 ? 0 : 2 * reach(terms) / (window + 1);
  const fromRun = terms.consecutive > 1 ? terms.consecutive / window : 0;
  return Math.max(fromTop, fromRun);
}
