import { GRAPH_FORMAT, type Graph, type Library, type LibraryEntry, type SettingValue } from "./graph";

export type ComposerTemplate = {
  id: string;
  label: string;
  build: () => Graph;
};

function defaultSettings(entry: LibraryEntry): Record<string, SettingValue> {
  const out: Record<string, SettingValue> = {};
  for (const setting of entry.card.settings) {
    if ("integer" in setting.kind) out[setting.name] = setting.kind.integer.default;
    else if ("number" in setting.kind) out[setting.name] = setting.kind.number.default;
    else if ("boolean" in setting.kind) out[setting.name] = setting.kind.boolean.default;
    else if ("choice" in setting.kind) out[setting.name] = setting.kind.choice.default;
  }
  return out;
}

/**
 * Starter graphs constructed dynamically from the live component library so
 * host-backed models (`timestral-forecaster@0.1.0`, `window-scorer@0.1.0`)
 * carry their exact pinned digests and valid wiring out of the box.
 */
export function composerTemplates(library: Library): ComposerTemplate[] {
  const templates: ComposerTemplate[] = [];
  const timestral = library.get("timestral-forecaster@0.1.0");
  const zscoreRule = library.get("zscore-rule@0.1.0");
  if (timestral) {
    templates.push({
      id: "timestral-forecast",
      label: "Timestral forecast monitor",
      build: () => {
        const nodes: Graph["nodes"] = [
          {
            id: "forecast",
            component: timestral.component,
            digest: timestral.digest,
            settings: defaultSettings(timestral),
          },
        ];
        const wires: Graph["wires"] = [{ from: "reading", to: "forecast.x" }];
        if (zscoreRule) {
          nodes.push({
            id: "rule",
            component: zscoreRule.component,
            digest: zscoreRule.digest,
            settings: defaultSettings(zscoreRule),
          });
          wires.push({ from: "forecast.residual", to: "rule.x" });
        }
        return {
          format: GRAPH_FORMAT,
          title: "Timestral forecast monitor",
          inputs: [{ id: "reading", reading: { source: "", entity: "", field: "" } }],
          nodes,
          wires,
        };
      },
    });
  }

  const windowScorer = library.get("window-scorer@0.1.0");
  if (windowScorer) {
    templates.push({
      id: "multivariate-window-scorer",
      label: "Multivariate correlation monitor",
      build: () => ({
        format: GRAPH_FORMAT,
        title: "Multivariate correlation monitor",
        inputs: [
          {
            id: "sensors",
            readings: [
              { source: "", entity: "", field: "" },
              { source: "", entity: "", field: "" },
            ],
          },
        ],
        nodes: [
          {
            id: "scorer",
            component: windowScorer.component,
            digest: windowScorer.digest,
            settings: defaultSettings(windowScorer),
          },
        ],
        wires: [{ from: "sensors", to: "scorer.x" }],
      }),
    });
  }

  return templates;
}
