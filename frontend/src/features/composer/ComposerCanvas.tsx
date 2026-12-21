import { useCallback, useMemo, useState } from "react";
import {
  Controls, MarkerType, ReactFlow, type OnConnectStartParams, type OnNodesChange,
} from "@xyflow/react";
import { useTheme } from "@/components/theme-provider";
import {
  connect, portRef, removeItem, disconnect, shapeLabel, splitRef, typeName, widths, wireIssue,
  type Graph, type GraphIssue, type Library, type Port, type PortType,
} from "./graph";
import { ComposerEdge, type ComposerFlowEdge } from "./ComposerEdge";
import { ComposerNode, type ComposerFlowNode, type NodePort } from "./ComposerNode";
import { ConnectingContext, inHandle, outHandle, type Connecting } from "./connecting";
import type { Positions } from "./layout";
import { arriving, fired, shortValue, type PortValue } from "./recording";
import "@xyflow/react/dist/style.css";

const nodeTypes = { composer: ComposerNode };
const edgeTypes = { composer: ComposerEdge };

const ROLE_NAMES = { transform: "Transform", model: "Model", calibrator: "Calibrator", rule: "Rule", "post-processing": "Post-processing" };

const portTitle = (direction: "Input" | "Output", port: Pick<Port, "name" | "type" | "shape">) =>
  `${direction} ${port.name}: ${typeName(port.type, 2)}${port.shape === "joint" ? ", all features together" : ", one feature at a time"}`;

/** The port ref a handle on a node stands for: a graph input's only output is the input's id. */
function handleRef(graph: Graph, node: string, handle: string): string {
  const port = handle.replace(/^(in|out):/, "");
  return graph.inputs.some(input => input.id === node) ? node : portRef(node, port);
}

type Props = {
  graph: Graph;
  library: Library;
  issues: GraphIssue[];
  positions: Positions;
  selected?: string;
  /** Every port's value at the replay's current tick, keyed as the recording keys them. */
  values?: Record<string, PortValue>;
  /** When true, the graph can be panned, zoomed, and clicked to inspect, but not edited. */
  readOnly?: boolean;
  onChange?: (graph: Graph) => void;
  onMove?: (positions: Positions) => void;
  onSelect: (id?: string) => void;
};

export function ComposerCanvas({
  graph,
  library,
  issues,
  positions,
  selected,
  values,
  readOnly = false,
  onChange,
  onMove,
  onSelect,
}: Props) {
  const { resolvedTheme } = useTheme();
  const [sizes, setSizes] = useState<Record<string, { width: number; height: number }>>({});
  const [start, setStart] = useState<OnConnectStartParams>();
  const [chosenWire, setChosenWire] = useState<string>();
  const { outlets } = useMemo(() => widths(graph, library), [graph, library]);

  const nodes = useMemo<ComposerFlowNode[]>(() => [
    ...graph.inputs.map((input): ComposerFlowNode => {
      const many = "readings" in input;
      const type: PortType = many ? "features" : "value";
      const title = many ? input.readings.map(reading => reading.entity).join(", ") : `${input.reading.entity} ${input.reading.field}`;
      return {
        id: input.id, type: "composer", position: positions[input.id] ?? { x: 0, y: 0 }, measured: sizes[input.id],
        selected: selected === input.id,
        data: {
          kind: "input", title, family: many ? `${input.readings.length} readings` : "Reading", inputs: [],
          outputs: [{ name: input.id, type, title: `${portTitle("Output", { name: input.id, type, shape: many ? "joint" : "per-feature" })}`,
            ...(values && { value: shortValue(values[input.id]) }) }],
          issues: 0,
        },
      };
    }),
    ...graph.nodes.map((node): ComposerFlowNode => {
      const entry = library.get(node.component);
      const valueAt = (port: Port, direction: "Input" | "Output") => direction === "Output"
        ? values?.[portRef(node.id, port.name)]
        : arriving(port, values?.[graph.wires.find(wire => wire.to === portRef(node.id, port.name))?.from ?? ""]);
      const ports = (list: Port[], direction: "Input" | "Output"): NodePort[] =>
        list.map(port => ({ name: port.name, type: port.type, title: portTitle(direction, port),
          ...(values && { value: shortValue(valueAt(port, direction)), fired: fired(valueAt(port, direction)) }) }));
      const outputs = entry ? ports(entry.card.outputs, "Output") : [];
      return {
        id: node.id, type: "composer", position: positions[node.id] ?? { x: 0, y: 0 }, measured: sizes[node.id],
        selected: selected === node.id,
        data: entry ? {
          kind: "component", title: entry.card.title, family: ROLE_NAMES[entry.card.role], role: entry.card.role,
          agent: entry.author.kind === "agent", inputs: ports(entry.card.inputs, "Input"), outputs,
          issues: issues.filter(issue => issue.node === node.id).length, fired: outputs.some(port => port.fired),
        } : { kind: "component", title: node.component, family: "Component", unknown: true, inputs: [], outputs: [], issues: 1 },
      };
    }),
  ], [graph, library, issues, positions, sizes, selected, values]);

  const edges = useMemo<ComposerFlowEdge[]>(() => graph.wires.flatMap((wire): ComposerFlowEdge[] => {
    const from = splitRef(wire.from);
    const to = splitRef(wire.to);
    const outlet = outlets.get(wire.from);
    if (to.port === undefined) return [];
    const id = JSON.stringify([wire.from, wire.to]);
    return [{
      id, type: "composer", source: from.node, target: to.node, selected: id === chosenWire,
      sourceHandle: outHandle(from.port ?? from.node), targetHandle: inHandle(to.port),
      markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14, color: `var(--cp-${outlet?.type === "value" ? "features" : outlet?.type ?? "features"})` },
      data: { wire, type: outlet?.type, label: outlet && shapeLabel(outlet), fired: fired(values?.[wire.from]) },
    }];
  }), [graph, outlets, chosenWire, values]);

  const issueFor = useCallback((connection: { source: string; target: string; sourceHandle?: string | null; targetHandle?: string | null }) => {
    if (!connection.sourceHandle || !connection.targetHandle) return "Pick a port.";
    return wireIssue(graph, library, handleRef(graph, connection.source, connection.sourceHandle),
      handleRef(graph, connection.target, connection.targetHandle));
  }, [graph, library]);

  const connecting = useMemo<Connecting | undefined>(() => {
    if (readOnly || !start?.nodeId || !start.handleId) return undefined;
    const { nodeId, handleId, handleType } = start;
    return {
      handle: (node, handle) => {
        const other = handle.startsWith("in:") ? "target" : "source";
        if (other === handleType) return undefined;
        return handleType === "source"
          ? issueFor({ source: nodeId, sourceHandle: handleId, target: node, targetHandle: handle })
          : issueFor({ source: node, sourceHandle: handle, target: nodeId, targetHandle: handleId });
      },
    };
  }, [readOnly, start, issueFor]);

  const onNodesChange: OnNodesChange<ComposerFlowNode> = changes => {
    const moved: Positions = {};
    const measured: typeof sizes = {};
    for (const change of changes) {
      if (change.type === "select" && change.selected) { setChosenWire(undefined); onSelect(change.id); }
      if (!readOnly && change.type === "position" && change.position) moved[change.id] = change.position;
      if (change.type === "dimensions" && change.dimensions) measured[change.id] = change.dimensions;
    }
    if (!readOnly && Object.keys(moved).length) onMove?.({ ...positions, ...moved });
    if (Object.keys(measured).length) setSizes(previous => ({ ...previous, ...measured }));
  };

  return <ConnectingContext.Provider value={connecting}>
    <div className="cp-canvas" aria-label="Graph">
      <ReactFlow<ComposerFlowNode, ComposerFlowEdge>
        nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
        forceColorMode={resolvedTheme} fitView fitViewOptions={{ padding: 0.15, maxZoom: 1 }} minZoom={0.2} maxZoom={2}
        nodesDraggable={!readOnly}
        nodesConnectable={!readOnly}
        onNodesChange={onNodesChange}
        onNodeClick={(_event, node) => { setChosenWire(undefined); onSelect(node.id); }}
        onPaneClick={() => { setChosenWire(undefined); onSelect(undefined); }}
        onEdgeClick={(_event, edge) => { setChosenWire(edge.id); onSelect(undefined); }}
        onEdgesChange={changes => {
          for (const change of changes) if (change.type === "select") setChosenWire(change.selected ? change.id : undefined);
        }}
        isValidConnection={connection => !readOnly && issueFor(connection) === null}
        onConnectStart={readOnly ? undefined : (_event, params) => setStart(params)}
        onConnectEnd={readOnly ? undefined : () => setStart(undefined)}
        onConnect={readOnly ? undefined : connection => {
          if (!connection.sourceHandle || !connection.targetHandle || issueFor(connection) !== null) return;
          onChange?.(connect(graph, handleRef(graph, connection.source, connection.sourceHandle),
            handleRef(graph, connection.target, connection.targetHandle)));
        }}
        onNodesDelete={readOnly ? undefined : deleted => onChange?.(deleted.reduce((next, node) => removeItem(next, node.id), graph))}
        onEdgesDelete={readOnly ? undefined : deleted => {
          setChosenWire(undefined);
          onChange?.(deleted.reduce((next, edge) => edge.data ? disconnect(next, edge.data.wire) : next, graph));
        }}
        deleteKeyCode={readOnly ? null : ["Backspace", "Delete"]}
      >
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  </ConnectingContext.Provider>;
}
