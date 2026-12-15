import { graphic, type EChartsType } from "echarts/core";
import { CHART_FONT } from "./echarts-theme";

type Plotted = readonly [time: number, value: number | null, ...rest: unknown[]];

/** One reading pane whose hovered value is ruled across the pane and named on its value axis. */
interface ValueCrosshairPane {
  gridIndex: number;
  yAxisId: string;
  /** The reading's plotted points in time order; a null value is a pause in the line. */
  points: readonly Plotted[];
  /** How far from the pointer a point may lie and still be named, as in the tooltip. */
  reach: number;
  format: (value: number) => string;
}

export interface ValueCrosshair {
  panes: ValueCrosshairPane[];
  lineColor: string;
  labelColor: string;
  labelBackground: string;
  labelBorder: string;
}

/**
 * The plotted value nearest the pointer's time, so the rule sits on the line rather
 * than at the pointer's height. None where the line is not drawn near the pointer.
 */
export const nearestValue = (points: readonly Plotted[], time: number, reach: number): number | undefined => {
  let low = 0;
  let high = points.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (points[middle]![0] < time) low = middle + 1;
    else high = middle;
  }
  let before = low - 1;
  while (before >= 0 && points[before]![1] === null) before -= 1;
  let after = low;
  while (after < points.length && points[after]![1] === null) after += 1;
  const candidates = [points[before], points[after]].filter((point): point is Plotted =>
    point !== undefined && Math.abs(point[0] - time) <= reach);
  const nearest = candidates.sort((a, b) => Math.abs(a[0] - time) - Math.abs(b[0] - time))[0];
  return nearest?.[1] ?? undefined;
};

interface Rect { x: number; y: number; width: number; height: number }
interface ChartWithGrids {
  getModel?: () => { getComponent?: (type: string, index: number) =>
    { coordinateSystem?: { getRect?: () => Rect } } | undefined } | undefined;
}

const gridRect = (chart: EChartsType, index: number): Rect | undefined =>
  (chart as unknown as ChartWithGrids).getModel?.()?.getComponent?.("grid", index)?.coordinateSystem?.getRect?.();

/**
 * Draws the value rules on the chart's own canvas, beside the time pointer. It keeps
 * the hovered time, so a redraw after new data or a zoom moves the rules with the line.
 */
export const createValueCrosshairLayer = (chart: EChartsType) => {
  let group: graphic.Group | undefined;
  let crosshair: ValueCrosshair | undefined;
  let hovered: number | undefined;
  let drawn = "";
  const rules = () => hovered === undefined || !crosshair ? [] : crosshair.panes.flatMap(pane => {
    const value = nearestValue(pane.points, hovered!, pane.reach);
    const rect = gridRect(chart, pane.gridIndex);
    if (value === undefined || !rect) return [];
    const pixel = chart.convertToPixel({ yAxisId: pane.yAxisId }, value);
    if (!Number.isFinite(pixel) || pixel < rect.y || pixel > rect.y + rect.height) return [];
    // Half a pixel off the grid keeps a one-pixel rule sharp.
    return [{ left: rect.x, right: rect.x + rect.width, y: Math.round(pixel) + 0.5, text: pane.format(value) }];
  });
  // Every canvas paint ends in a "finished" event that redraws; changing nothing then
  // leaves the canvas clean, so a resting pointer does not keep it repainting.
  const draw = () => {
    const next = rules();
    const key = JSON.stringify([next, crosshair?.lineColor, crosshair?.labelColor, crosshair?.labelBackground, crosshair?.labelBorder]);
    if (key === drawn) return;
    drawn = key;
    group?.removeAll();
    if (!next.length || !crosshair) return;
    if (!group) chart.getZr().add(group = new graphic.Group());
    for (const { left, right, y, text } of next) {
      group.add(new graphic.Line({ silent: true, z: 50, shape: { x1: left, y1: y, x2: right, y2: y },
        style: { stroke: crosshair.lineColor, lineWidth: 1, opacity: 0.55, lineDash: [4, 3] } }));
      group.add(new graphic.Text({ silent: true, z: 51, x: left - 3, y,
        style: { text, fill: crosshair.labelColor, backgroundColor: crosshair.labelBackground,
          borderColor: crosshair.labelBorder, borderWidth: 1,
          fontFamily: CHART_FONT, fontSize: 12, padding: [5, 7], borderRadius: 3, align: "right", verticalAlign: "middle" } }));
    }
  };
  return {
    /** The panes to rule, from the newest option. */
    set: (next: ValueCrosshair | undefined) => { crosshair = next; },
    /** The time under the pointer, or none once the pointer has left. */
    hover: (time: number | undefined) => { hovered = time; draw(); },
    redraw: draw,
  };
};
