import { useMemo } from "react";
import { splitRef, widths, type Graph, type Library, type PortType, type Role } from "./graph";
import { placeAll, type Positions } from "./layout";

const INPUT_W = 168;
const NODE_W = 196;
const BOX_H = 62;
const PAD = 24;

const ROLE_LABELS: Record<Role, string> = {
  transform: "TRANSFORM",
  model: "MODEL",
  calibrator: "CALIBRATOR",
  rule: "RULE",
  "post-processing": "POST",
};

function roleColor(role?: Role): string {
  switch (role) {
    case "transform": return "var(--cp-features)";
    case "model": return "var(--cp-score)";
    case "calibrator": return "var(--cp-p-value)";
    case "rule": return "var(--cp-event)";
    case "post-processing": return "var(--cp-alarm)";
    default: return "var(--cp-alarm)";
  }
}

function wireColor(type?: PortType): string {
  if (!type || type === "value" || type === "features") return "var(--cp-features)";
  if (type === "score") return "var(--cp-score)";
  if (type === "p-value") return "var(--cp-p-value)";
  if (type === "event") return "var(--cp-event)";
  return "var(--cp-alarm)";
}

const truncate = (text: string, max: number) =>
  text.length > max ? `${text.slice(0, max - 1)}…` : text;

/**
 * Pure static SVG DAG preview of an `aberration.graph/1` graph.
 * Renders arbitrary branching and merging topologies without scroll/zoom hijacking.
 */
export function GraphPreviewSvg({
  graph,
  positions,
  library,
  className,
}: {
  graph: Graph;
  positions?: Positions;
  library?: Library;
  className?: string;
}) {
  const placed = useMemo(() => placeAll(graph, positions), [graph, positions]);
  const outlets = useMemo(() => (library ? widths(graph, library).outlets : undefined), [graph, library]);

  const boxes = useMemo(() => {
    const inputBoxes = graph.inputs.map(input => {
      const pos = placed[input.id] ?? { x: 0, y: 0 };
      const many = "readings" in input;
      const rawTitle = many
        ? input.readings.map(reading => reading.entity || reading.field).filter(Boolean).join(", ") || input.id
        : [input.reading.entity, input.reading.field].filter(Boolean).join(" ") || input.id;
      return {
        id: input.id,
        x: pos.x,
        y: pos.y,
        w: INPUT_W,
        h: BOX_H,
        kind: "input" as const,
        tag: many ? `${input.readings.length} READINGS` : "READING",
        title: rawTitle,
        color: "var(--cp-alarm)",
        agent: false,
      };
    });
    const nodeBoxes = graph.nodes.map(node => {
      const pos = placed[node.id] ?? { x: 0, y: 0 };
      const entry = library?.get(node.component);
      const role = entry?.card.role;
      return {
        id: node.id,
        x: pos.x,
        y: pos.y,
        w: NODE_W,
        h: BOX_H,
        kind: "node" as const,
        tag: role ? ROLE_LABELS[role] : "STEP",
        title: entry?.card.title ?? node.component.split("@")[0] ?? node.id,
        color: roleColor(role),
        agent: entry?.author.kind === "agent",
      };
    });
    return [...inputBoxes, ...nodeBoxes];
  }, [graph, placed, library]);

  const byId = useMemo(() => new Map(boxes.map(box => [box.id, box])), [boxes]);

  const wires = useMemo(() => {
    const outGroups = new Map<string, number>();
    const inGroups = new Map<string, number>();
    for (const wire of graph.wires) {
      const fromNode = splitRef(wire.from).node;
      const toNode = splitRef(wire.to).node;
      outGroups.set(fromNode, (outGroups.get(fromNode) ?? 0) + 1);
      inGroups.set(toNode, (inGroups.get(toNode) ?? 0) + 1);
    }
    const outSeen = new Map<string, number>();
    const inSeen = new Map<string, number>();

    return graph.wires.flatMap((wire, index) => {
      const fromNode = splitRef(wire.from).node;
      const toNode = splitRef(wire.to).node;
      const src = byId.get(fromNode);
      const dst = byId.get(toNode);
      if (!src || !dst) return [];

      const outIdx = outSeen.get(fromNode) ?? 0;
      outSeen.set(fromNode, outIdx + 1);
      const inIdx = inSeen.get(toNode) ?? 0;
      inSeen.set(toNode, inIdx + 1);

      const outTotal = outGroups.get(fromNode) ?? 1;
      const inTotal = inGroups.get(toNode) ?? 1;
      const x1 = src.x + src.w;
      const y1 = src.y + ((outIdx + 1) / (outTotal + 1)) * src.h;
      const x2 = dst.x;
      const y2 = dst.y + ((inIdx + 1) / (inTotal + 1)) * dst.h;
      const dx = Math.max(40, Math.abs(x2 - x1) * 0.45);
      const d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
      const color = wireColor(outlets?.get(wire.from)?.type);
      return [{ id: `${wire.from}->${wire.to}:${index}`, d, x2, y2, color }];
    });
  }, [graph.wires, byId, outlets]);

  if (boxes.length === 0) {
    return null;
  }

  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const box of boxes) {
    if (box.x < minX) minX = box.x;
    if (box.y < minY) minY = box.y;
    if (box.x + box.w > maxX) maxX = box.x + box.w;
    if (box.y + box.h > maxY) maxY = box.y + box.h;
  }
  const viewX = minX - PAD;
  const viewY = minY - PAD;
  const viewW = Math.max(240, maxX - minX + PAD * 2);
  const viewH = Math.max(100, maxY - minY + PAD * 2);

  return <svg
    className={className ? `cp-svg-preview ${className}` : "cp-svg-preview"}
    viewBox={`${viewX} ${viewY} ${viewW} ${viewH}`}
    preserveAspectRatio="xMidYMid meet"
    role="img"
    aria-label={`Graph preview of ${graph.title || "component graph"} with ${graph.inputs.length} inputs and ${graph.nodes.length} steps`}
  >
    <g className="cp-svg-wires">
      {wires.map(wire => <g key={wire.id}>
        <path d={wire.d} fill="none" stroke={wire.color} strokeWidth={2.2} strokeOpacity={0.85} />
        <circle cx={wire.x2} cy={wire.y2} r={3.5} fill={wire.color} />
      </g>)}
    </g>
    <g className="cp-svg-nodes">
      {boxes.map(box => <g key={box.id} transform={`translate(${box.x}, ${box.y})`}>
        <title>{box.title}</title>
        <rect
          width={box.w}
          height={box.h}
          rx={10}
          fill="hsl(var(--card))"
          stroke={box.color}
          strokeWidth={1.6}
          strokeOpacity={0.75}
        />
        <rect
          width={box.w}
          height={box.h}
          rx={10}
          fill={box.color}
          fillOpacity={0.08}
        />
        <text
          x={12}
          y={22}
          fill={box.color}
          fontSize={12}
          fontWeight={600}
          letterSpacing="0.05em"
        >
          {box.tag}
        </text>
        {box.agent && <circle cx={box.w - 14} cy={17} r={4.5} fill="var(--cp-agent)">
          <title>Written by an agent</title>
        </circle>}
        <text
          x={12}
          y={44}
          fill="hsl(var(--foreground))"
          fontSize={14}
          fontWeight={600}
        >
          {truncate(box.title, box.kind === "input" ? 18 : 21)}
        </text>
      </g>)}
    </g>
  </svg>;
}
