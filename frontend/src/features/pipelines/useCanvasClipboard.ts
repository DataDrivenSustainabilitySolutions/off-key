import { useRef, type RefObject } from "react";
import type { ReactFlowInstance } from "@xyflow/react";
import {
  copySteps,
  duplicateSteps,
  fragmentSize,
  holdSteps,
  pastedNote,
  pasteSteps,
  type Pasted,
  type StepFragment,
} from "./clipboard";
import type { PipelineComponent } from "./contracts";
import { removeElements, snap, type GraphDocument } from "./model";
import { plural } from "./scope";
import { NODE_SIZE } from "./semantics";
import { switchSteps } from "./stepSwitch";
import type { CanvasNode, HistoryMode } from "./types";
import { useStepShortcuts } from "./useStepShortcuts";
import type { CoveredEdges } from "./viewport";

type Options = {
  surface: RefObject<HTMLDivElement | null>;
  flow: ReactFlowInstance<CanvasNode> | undefined;
  document: GraphDocument;
  components: PipelineComponent[];
  selection: string[];
  readOnly: boolean;
  snapToGrid: boolean;
  insets?: CoveredEdges;
  onChange: (document: GraphDocument, history?: HistoryMode) => void;
  onSelect: (id?: string) => void;
  onSelectionChange: (ids: string[]) => void;
  setSelectedEdges: (edges: string[]) => void;
  setInserted: (ids: string[]) => void;
  setFeedback: (message: string) => void;
};

export function useCanvasClipboard({
  surface,
  flow,
  document,
  components,
  selection,
  readOnly,
  snapToGrid,
  insets,
  onChange,
  onSelect,
  onSelectionChange,
  setSelectedEdges,
  setInserted,
  setFeedback,
}: Options) {
  // Where the pointer is over the canvas; steps pasted by key land there.
  const pointer = useRef<{ x: number; y: number }>(undefined);

  // Card centred under the pointer, its corner snapped to the grid as a drop is.
  const placeAt = (clientX: number, clientY: number) => {
    const center = flow?.screenToFlowPosition({ x: clientX, y: clientY }, { snapToGrid: false }) ?? { x: clientX, y: clientY };
    const position = { x: center.x - NODE_SIZE.width / 2, y: center.y - NODE_SIZE.height / 2 };
    return snapToGrid ? { x: snap(position.x), y: snap(position.y) } : position;
  };

  /** The pointer over the canvas, or the middle of the part of it that nothing covers, on the screen. */
  const aimOnScreen = () => {
    const box = surface.current?.getBoundingClientRect();
    return pointer.current ?? (box ? {
      x: (box.left + (insets?.left ?? 0) + box.right - (insets?.right ?? 0)) / 2,
      y: (box.top + (insets?.top ?? 0) + box.bottom - (insets?.bottom ?? 0)) / 2,
    } : { x: 0, y: 0 });
  };

  /** The same place on the graph. */
  const aim = () => {
    const point = aimOnScreen();
    return flow?.screenToFlowPosition(point, { snapToGrid: false }) ?? point;
  };

  /** Show what a paste or a duplicate added: the settings of one step, or the steps as a group. */
  const placed = (verb: string, result: Pasted | undefined) => {
    if (!result) return false;
    setFeedback(pastedNote(verb, result));
    const [first, ...others] = result.ids;
    if (!first) return true;
    onChange(result.document);
    setSelectedEdges([]);
    if (others.length) onSelectionChange(result.ids);
    else onSelect(first);
    setInserted(result.ids);
    return true;
  };

  /** Steps as text for the clipboard, the chosen ones unless others are named; a cut takes them out of the design. */
  const copy = (cut = false, ids = selection) => {
    const fragment = cut && readOnly ? undefined : copySteps(document, ids);
    if (!fragment) return undefined;
    const text = holdSteps(fragment);
    if (cut) {
      onChange(removeElements(document, { nodeIds: ids }));
      onSelect(undefined);
    }
    setFeedback(`${cut ? "Cut" : "Copied"} ${plural(fragment.steps.length, "step")}.`);
    return text;
  };

  /** A menu has no clipboard event to write to, so it asks the browser; Paste in the menu works without it. */
  const copyFromMenu = (cut = false, ids = selection) => {
    const text = copy(cut, ids);
    if (text) void navigator.clipboard?.writeText(text).catch(() => {});
  };

  /** Add steps centred on a place of the graph. */
  const paste = (fragment: StepFragment, centre: { x: number; y: number }) => {
    if (readOnly) return;
    const size = fragmentSize(fragment);
    placed("Pasted", pasteSteps(document, fragment, components, { x: centre.x - size.width / 2, y: centre.y - size.height / 2 }));
  };

  const duplicate = (ids = selection) => !readOnly && placed("Duplicated", duplicateSteps(document, ids, components));

  /** Switch steps off, or on again when none of them is on. Steps that cannot stand aside stay as they are. */
  const switchChosen = (ids = selection) => {
    if (readOnly || !ids.length) return false;
    const turned = switchSteps(document, ids, components);
    if (turned) onChange(turned.document);
    setFeedback(turned ? `Switched ${turned.off ? "off" : "on"} ${plural(turned.ids.length, "step")}.`
      : "Only a step that changes features can be switched off.");
    return true;
  };

  useStepShortcuts(surface, {
    copy: (cut) => copy(cut),
    paste: (fragment) => paste(fragment, aim()),
    duplicate,
    switch: switchChosen,
    selectAll: () => {
      const ids = document.definition.nodes.map((node) => node.id);
      if (ids.length) onSelectionChange(ids);
      return ids.length > 0;
    },
  });

  const trackPointer = (point?: { x: number; y: number }) => {
    pointer.current = point;
  };

  return {
    trackPointer,
    placeAt,
    aimOnScreen,
    copyFromMenu,
    paste,
    duplicate,
    switchChosen,
  };
}
