import { BaseEdge, EdgeLabelRenderer, getSmoothStepPath, type Edge, type EdgeProps } from "@xyflow/react";
import type { PortType, Wire } from "./graph";

type ComposerEdgeData = { wire: Wire; type?: PortType; label?: string; fired?: boolean };
export type ComposerFlowEdge = Edge<ComposerEdgeData, "composer">;

/** A wire, coloured by what it carries, with its shape written on it: "3 features". */
export function ComposerEdge({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data, selected, markerEnd }:
  EdgeProps<ComposerFlowEdge>) {
  const [path, labelX, labelY] = getSmoothStepPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, borderRadius: 5 });
  const type = data?.type ?? "value";
  return <>
    <BaseEdge id={id} path={path} markerEnd={markerEnd} className={`cp-wire cp-type--${type}${selected ? " is-selected" : ""}${data?.fired ? " is-fired" : ""}`} />
    {data?.label && <EdgeLabelRenderer>
      <span className={`cp-wire-label cp-type--${type} nodrag nopan`}
        style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)` }}>{data.label}</span>
    </EdgeLabelRenderer>}
  </>;
}
