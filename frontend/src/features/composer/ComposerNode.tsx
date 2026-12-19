import { useContext } from "react";
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import { Bot } from "lucide-react";
import { ConnectingContext, inHandle, outHandle } from "./connecting";
import type { PortType, Role } from "./graph";

export type NodePort = {
  name: string;
  type: PortType;
  /** Plain words for the port, its type and shape. */
  title: string;
  /** The port's value at the replay's current tick, in a few characters. */
  value?: string;
  fired?: boolean;
};

type ComposerNodeData = {
  kind: "input" | "component";
  title: string;
  /** The role for a component, "Reading" or "Readings" for a graph input. */
  family: string;
  role?: Role;
  agent?: boolean;
  /** No card for this component in the library: its ports are not known. */
  unknown?: boolean;
  inputs: NodePort[];
  outputs: NodePort[];
  issues: number;
  fired?: boolean;
};

export type ComposerFlowNode = Node<ComposerNodeData, "composer">;

function PortRow({ node, port, direction, connectable }: {
  node: string; port: NodePort; direction: "input" | "output"; connectable: boolean;
}) {
  const connecting = useContext(ConnectingContext);
  const handle = direction === "input" ? inHandle(port.name) : outHandle(port.name);
  const issue = connecting?.handle(node, handle);
  const hint = issue === null ? " is-compatible" : issue ? " is-incompatible" : "";
  return <li className={`cp-port cp-port--${direction}${port.fired ? " is-fired" : ""}`}>
    <Handle id={handle} type={direction === "input" ? "target" : "source"}
      position={direction === "input" ? Position.Left : Position.Right}
      isConnectable={connectable} isConnectableEnd={connectable && !issue}
      className={`cp-dot cp-type--${port.type}${hint}`}
      title={issue ? `${port.title}. ${issue}` : port.title} aria-label={port.title} />
    <span className="cp-port-name">{port.name}</span>
    {port.value !== undefined && <output className="cp-port-value" title={port.value}>{port.value}</output>}
  </li>;
}

export function ComposerNode({ id, data, selected, isConnectable }: NodeProps<ComposerFlowNode>) {
  const connectable = isConnectable && !data.unknown;
  return <div className={`cp-node${selected ? " is-selected" : ""}${data.fired ? " is-fired" : ""}`}
    data-kind={data.kind} data-role={data.role}>
    <span className="cp-node-family">
      {data.family}
      {data.agent && <span className="cp-agent-mark" title="Written by an agent"><Bot size={12} aria-hidden />Agent</span>}
    </span>
    <strong className="cp-node-title" title={data.title}>{data.title}</strong>
    <div className="cp-node-ports">
      <ul aria-label="Inputs">{data.inputs.map(port =>
        <PortRow key={port.name} node={id} port={port} direction="input" connectable={connectable} />)}</ul>
      <ul aria-label="Outputs">{data.outputs.map(port =>
        <PortRow key={port.name} node={id} port={port} direction="output" connectable={connectable} />)}</ul>
    </div>
    {(data.unknown || data.issues > 0) && <span className="cp-node-issue">
      {data.unknown ? "Not in the library" : `${data.issues} ${data.issues === 1 ? "issue" : "issues"}`}</span>}
  </div>;
}
