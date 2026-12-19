import { runOrder, splitRef, type Graph } from "./graph";

export type Positions = Record<string, { x: number; y: number }>;

const COLUMN = 290;
const ROW = 150;

/** Places every input and node not yet placed: a column per step from the inputs, in graph order down each column. */
export function placeAll(graph: Graph, known: Positions = {}): Positions {
  const depth = new Map<string, number>(graph.inputs.map(input => [input.id, 0]));
  for (const id of runOrder(graph) ?? graph.nodes.map(node => node.id)) {
    const before = graph.wires.filter(wire => splitRef(wire.to).node === id).map(wire => depth.get(splitRef(wire.from).node) ?? 0);
    depth.set(id, before.length ? Math.max(...before) + 1 : 1);
  }
  const placed: Positions = { ...known };
  const rows = new Map<number, number>();
  for (const id of [...graph.inputs.map(input => input.id), ...graph.nodes.map(node => node.id)]) {
    const column = depth.get(id) ?? 1;
    const row = rows.get(column) ?? 0;
    rows.set(column, row + 1);
    placed[id] ??= { x: column * COLUMN, y: row * ROW };
  }
  return placed;
}

/** A free place for a new item: below everything in the first step column. */
export function placeNew(positions: Positions, column = 1): { x: number; y: number } {
  const x = column * COLUMN;
  const below = Object.values(positions).filter(place => Math.abs(place.x - x) < COLUMN / 2).map(place => place.y + ROW);
  return { x, y: below.length ? Math.max(...below) : 0 };
}
