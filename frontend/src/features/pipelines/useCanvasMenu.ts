import { useRef, useState, type MouseEvent, type PointerEvent } from "react";
import type { ReactFlowInstance } from "@xyflow/react";
import { addBlockAfter, blockChain, blockChoices, blockedBy, insertBlock, placeBlock, type BlockOutcome } from "./blocks";
import { heldSteps, type StepFragment } from "./clipboard";
import { stepMenu, type Menu, type MenuItem } from "./contextMenu";
import type { PipelineBlock, PipelineComponent } from "./contracts";
import {
  addAfter,
  addBlocker,
  afterBlocker,
  disconnectEdge,
  disconnectNode,
  duplicateBlocker,
  insertBlocker,
  insertOnEdge,
  nodeOptionLabeler,
  removeElements,
  type GraphDocument,
  type Link,
} from "./model";
import { noteBlocker, removeNote } from "./notes";
import type { NoteWriting } from "./PipelineNotes";
import { plural } from "./scope";
import { edgeId, NODE_SIZE, switchedOff } from "./semantics";
import { SHORTCUTS } from "./shortcuts";
import { switchOffBlocker, switchSteps } from "./stepSwitch";
import type { CanvasNode, HistoryMode } from "./types";

/** What a right-click, long-press or the menu key was aimed at. */
export type MenuTarget =
  | { kind: "pane"; position: { x: number; y: number } }
  | { kind: "node"; id: string }
  | { kind: "edge"; link: Link }
  | { kind: "note"; id: string };

const LONG_PRESS_MS = 500;
const LONG_PRESS_SLOP = 10;

const nodeName = (document: GraphDocument, components: PipelineComponent[], id: string) =>
  nodeOptionLabeler(document, components)(document.definition.nodes.find((node) => node.id === id));

type Options = {
  document: GraphDocument;
  components: PipelineComponent[];
  blocks: PipelineBlock[];
  selection: string[];
  readOnly: boolean;
  flow: ReactFlowInstance<CanvasNode> | undefined;
  placeAt: (clientX: number, clientY: number) => { x: number; y: number };
  applied: (result: { document: GraphDocument; id: string } | undefined) => void;
  onAdd: (componentId: string, position?: { x: number; y: number }) => void;
  onChange: (document: GraphDocument, history?: HistoryMode) => void;
  onSelect: (id?: string) => void;
  onConfigure?: (id: string) => void;
  onSaveBlock?: (from: string) => void;
  setOpenWire: (wire: undefined) => void;
  setSelectedEdges: (edges: string[]) => void;
  setRenaming: (id: string) => void;
  setNoteWriting: (writing: NoteWriting) => void;
  writeNote: (card: { x: number; y: number }) => void;
  paste: (fragment: StepFragment, centre: { x: number; y: number }) => void;
  duplicate: (ids?: string[]) => boolean;
  copyFromMenu: (cut?: boolean, ids?: string[]) => void;
  switchChosen: (ids?: string[]) => boolean;
};

export function useCanvasMenu({
  document,
  components,
  blocks,
  selection,
  readOnly,
  flow,
  placeAt,
  applied,
  onAdd,
  onChange,
  onSelect,
  onConfigure,
  onSaveBlock,
  setOpenWire,
  setSelectedEdges,
  setRenaming,
  setNoteWriting,
  writeNote,
  paste,
  duplicate,
  copyFromMenu,
  switchChosen,
}: Options) {
  // A menu belongs to the graph it was opened on; any edit closes it, as a wire's menu does.
  const [contextMenu, setContextMenu] = useState<{
    x: number;
    y: number;
    target: MenuTarget;
    definition: GraphDocument["definition"];
    returnFocus: Element | null;
  }>();
  const shownMenu = contextMenu?.definition === document.definition ? contextMenu : undefined;

  const openMenu = (x: number, y: number, target: MenuTarget) => {
    if (readOnly || !flow) return;
    setOpenWire(undefined);
    setContextMenu({ x, y, target, definition: document.definition, returnFocus: window.document.activeElement });
  };

  const closeMenu = (restore?: boolean) => {
    const returnFocus = shownMenu?.returnFocus;
    setContextMenu(undefined);
    if (restore && returnFocus instanceof HTMLElement) returnFocus.focus({ preventScroll: true });
  };

  /** Every block as a menu entry; one that cannot be added here stays listed and says why. */
  const blockItems = (add: (block: PipelineBlock) => BlockOutcome): MenuItem[] =>
    blockChoices(blocks, components, add).map(({ block, detail, outcome }) => ({
      key: `block:${block.id}`, label: block.name, detail, blocked: blockedBy(outcome),
      run: () => { if (!("blocked" in outcome)) applied(outcome); },
    }));
  const anyFits = (items: MenuItem[]) => items.some((item) => !item.blocked);

  const menuFor = (target: MenuTarget): Menu => {
    if (target.kind === "pane") {
      const add = stepMenu("Add a step",
        components.filter((component) => !addBlocker(document.definition, component)),
        (component) => onAdd(component.id, target.position),
        "No step can be added. The design has reached its limit.",
        blockItems((block) => placeBlock(document, block, components, target.position)));
      const held = heldSteps();
      // The card a new step would get stands centred on the place; a note and pasted steps are centred there too.
      return { ...add, items: [...add.items,
        { key: "note", label: "Add a note", keys: SHORTCUTS.note, separated: true,
          blocked: noteBlocker(document), run: () => writeNote(target.position) },
        ...(held ? [{ key: "paste", label: "Paste", detail: plural(held.steps.length, "step"), keys: SHORTCUTS.paste,
          run: () => paste(held, { x: target.position.x + NODE_SIZE.width / 2, y: target.position.y + NODE_SIZE.height / 2 }) }] : []),
      ] };
    }
    if (target.kind === "edge") {
      const between = `${nodeName(document, components, target.link.source)} and ${nodeName(document, components, target.link.target)}`;
      const fitting = components.filter((component) => !insertBlocker(document.definition, target.link, component, components));
      const offered = blockItems((block) => insertBlock(document, target.link, block, components));
      return { label: `Connection between ${between}`, items: [
        { key: "insert", label: "Insert here",
          blocked: fitting.length || anyFits(offered) ? undefined : "No step fits this connection.",
          submenu: stepMenu("Insert a step", fitting,
            (component) => applied(insertOnEdge(document, target.link, component, components)), "No step fits this connection.",
            offered) },
        { key: "delete", label: "Delete connection", destructive: true, separated: true,
          run: () => { setSelectedEdges([]); onChange({ ...document, definition: disconnectEdge(document.definition, target.link) }); } },
      ] };
    }
    if (target.kind === "note") return { label: "Note", items: [
      { key: "edit", label: "Edit", run: () => setNoteWriting({ id: target.id }) },
      { key: "delete", label: "Delete", keys: SHORTCUTS.remove, destructive: true, separated: true,
        run: () => onChange(removeNote(document, target.id)) },
    ] };
    const { id } = target;
    // A step chosen with others answers for all of them.
    if (selection.length > 1 && selection.includes(id)) {
      const turn = switchSteps(document, selection, components);
      return { label: plural(selection.length, "step"), items: [
        { key: "duplicate", label: "Duplicate", keys: SHORTCUTS.duplicate, run: () => { duplicate(); } },
        { key: "copy", label: "Copy", keys: SHORTCUTS.copy, run: () => copyFromMenu() },
        { key: "cut", label: "Cut", keys: SHORTCUTS.cut, run: () => copyFromMenu(true) },
        { key: "switch", label: turn?.off === false ? "Switch on" : "Switch off",
          detail: turn && turn.ids.length < selection.length ? plural(turn.ids.length, "step") : undefined, keys: SHORTCUTS.switch,
          blocked: turn ? undefined : "None of these steps changes features.", run: () => { switchChosen(); } },
        { key: "delete", label: "Delete", keys: SHORTCUTS.remove, destructive: true, separated: true,
          run: () => { onChange(removeElements(document, { nodeIds: selection })); onSelect(undefined); } },
      ] };
    }
    const connected = document.definition.edges.some((edge) => edge.source === id || edge.target === id);
    const after = components.filter((component) => !afterBlocker(document, id, component, components));
    const node = document.definition.nodes.find((item) => item.id === id);
    const off = !!switchedOff(document.layout, node);
    const blocksAfter = blockItems((block) => addBlockAfter(document, id, block, components));
    return { label: nodeName(document, components, id), items: [
      { key: "rename", label: "Rename", keys: SHORTCUTS.rename, run: () => setRenaming(id) },
      { key: "configure", label: "Configure", run: () => (onConfigure ?? onSelect)(id) },
      { key: "after", label: "Add after", separated: true,
        blocked: node?.kind === "output" ? "Evidence output is the last step."
          : after.length || anyFits(blocksAfter) ? undefined : "No step takes this step's output.",
        submenu: stepMenu("Add after", after, (component) => applied(addAfter(document, id, component, components)),
          "No step takes this step's output.", blocksAfter) },
      { key: "duplicate", label: "Duplicate", keys: SHORTCUTS.duplicate,
        blocked: duplicateBlocker(document.definition, id, components), run: () => { duplicate([id]); } },
      { key: "copy", label: "Copy", keys: SHORTCUTS.copy, run: () => copyFromMenu(false, [id]) },
      // Listed for the steps it is for; elsewhere it would only say that it cannot be done.
      ...(node?.kind === "transform" ? [{ key: "switch", label: off ? "Switch on" : "Switch off",
        keys: SHORTCUTS.switch, blocked: off ? undefined : switchOffBlocker(document, id, components),
        run: () => { switchChosen([id]); } }] : []),
      ...(onSaveBlock ? [{ key: "block", label: "Save as block",
        blocked: blockChain(document.definition, id).length ? undefined : "A block holds steps between the input and a detector.",
        run: () => onSaveBlock(id) }] : []),
      { key: "disconnect", label: "Disconnect", blocked: connected ? undefined : "This step has no connections.",
        run: () => onChange(disconnectNode(document, id)) },
      { key: "delete", label: "Delete", keys: SHORTCUTS.remove, destructive: true, separated: true,
        run: () => { onChange(removeElements(document, { nodeIds: [id] })); onSelect(undefined); } },
    ] };
  };

  // Touch has no right button: holding still on the canvas opens the same menu.
  const press = useRef<{ timer?: number; x: number; y: number; target: Element; fired: boolean }>(undefined);

  const targetAt = (element: Element | null, clientX: number, clientY: number): MenuTarget | undefined => {
    const node = element?.closest(".react-flow__node")?.getAttribute("data-id");
    if (node) return { kind: "node", id: node };
    const note = element?.closest("[data-note]")?.getAttribute("data-note");
    if (note) return { kind: "note", id: note };
    const edge = element?.closest(".react-flow__edge")?.getAttribute("data-id");
    const link = edge ? document.definition.edges.find((item) => edgeId(item) === edge) : undefined;
    if (link) return { kind: "edge", link: { source: link.source, target: link.target } };
    if (element?.closest(".react-flow__pane")) return { kind: "pane", position: placeAt(clientX, clientY) };
  };

  const contextMenuAt = (event: { clientX: number; clientY: number; preventDefault: () => void }, target: MenuTarget) => {
    if (readOnly) return;
    event.preventDefault();
    // A touch device may report its own long-press after ours; one gesture opens one menu.
    if (press.current) {
      window.clearTimeout(press.current.timer);
      if (press.current.fired) return;
      press.current.fired = true;
    }
    openMenu(event.clientX, event.clientY, target);
  };

  const endPress = () => { if (press.current) window.clearTimeout(press.current.timer); };

  const startTouchPress = (event: PointerEvent) => {
    if (readOnly || event.pointerType !== "touch") return;
    endPress();
    const target = event.target as Element;
    const { clientX: x, clientY: y } = event;
    press.current = { x, y, target, fired: false, timer: window.setTimeout(() => {
      const aimed = targetAt(target, x, y);
      if (!aimed || !press.current || press.current.fired) return;
      press.current.fired = true;
      openMenu(x, y, aimed);
    }, LONG_PRESS_MS) };
  };

  const moveTouchPress = (clientX: number, clientY: number) => {
    const current = press.current;
    if (current && !current.fired && Math.hypot(clientX - current.x, clientY - current.y) > LONG_PRESS_SLOP) endPress();
  };

  const consumeTouchClick = (event: MouseEvent) => {
    // Lifting the finger after a long-press does not also select or connect.
    if (press.current?.fired) { event.stopPropagation(); event.preventDefault(); }
    press.current = undefined;
  };

  return {
    shownMenu,
    openMenu,
    closeMenu,
    menuFor,
    targetAt,
    contextMenuAt,
    endPress,
    startTouchPress,
    moveTouchPress,
    consumeTouchClick,
  };
}
