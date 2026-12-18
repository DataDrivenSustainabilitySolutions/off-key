import { useNow } from "@/hooks/use-now";
import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { ChevronRight } from "lucide-react";
import { AnomalyCount, SourceDot } from "@/components/source-state/SourceDot";
import type { ExplorerNode } from "@/domain/system/navigationIndex";
import { isReadingLeaf, type ReadingActivitySource } from "@/domain/system/readingActivity";
import { brokerProblem, readingState, type ReadingWatchers } from "@/domain/system/sourceState";
import type { CatalogueRow } from "./catalogue-tree";
import { useLiveStatus } from "./use-live-status";

export type ListPosition = { offset: number };
/** What a top-level row shows beyond its name: its own status mark, a meta line and actions beside it. */
export type RootRowParts = { mark: ReactNode; meta?: string; actions?: ReactNode; tone?: "positive" | "warning" | "danger" | "neutral" };
type Props = {
  rows: CatalogueRow[];
  /** Identifies what the list shows (the tree, a collection, a search); each keeps its own scroll position. */
  viewKey: string;
  positions: Map<string, ListPosition>;
  /** The source the page shows, which is not necessarily the focused or expanded row. */
  selectedKey: string | null;
  onOpen: (node: ExplorerNode) => void;
  /** Shows or hides a row's children. Expanding never changes the selected source. */
  onToggle?: (row: CatalogueRow) => void;
  activity?: ReadingActivitySource;
  /** The running monitors of each reading, for anomaly and problem states. */
  watchers?: ReadingWatchers;
  emptyMessage?: string;
  emptyAction?: { label: string; onClick: () => void };
  /** Parts for a top-level row, such as a broker's connection check and recording actions. */
  rootRow?: (row: CatalogueRow) => RootRowParts | undefined;
};

const TREE_ROW = 32;
const SEARCH_ROW = 48;
const ROOT_ROW = 52;

/**
 * The sidebar's catalogue rows, virtualized for large catalogues. Rows are a
 * list of buttons with one tab stop; arrow keys move between them and open or
 * close branches like a file tree, while Enter shows the row's source.
 */
export function ExplorerList({ rows, viewKey, positions, selectedKey, onOpen, onToggle, activity, watchers, emptyMessage = "No items here.", emptyAction, rootRow }: Props) {
  const scroll = useRef<HTMLDivElement>(null);
  const activityId = useId();
  const liveStatus = useLiveStatus(activity?.telemetry);
  const search = viewKey.startsWith("search:");
  const [activeKey, setActiveKey] = useState<string | null>(null);
  // Keep this imperative viewport adapter outside React Compiler memoization.
  // eslint-disable-next-line react-hooks/incompatible-library
  const virtualizer = useVirtualizer({
    count: rows.length, getScrollElement: () => scroll.current,
    estimateSize: (index) => search ? SEARCH_ROW : rootRow && rows[index]!.depth === 0 ? ROOT_ROW : TREE_ROW, overscan: 8, initialOffset: positions.get(viewKey)?.offset ?? 0,
    getItemKey: (index) => rows[index]!.node.key,
  });
  const items = virtualizer.getVirtualItems();
  const hasIndicators = !!activity && items.some(item => isReadingLeaf(rows[item.index]!.node));
  const now = useNow(1000, hasIndicators);

  // Each view returns to where it was left: clearing a search restores the tree
  // as it was, unless the search chose a source, which the tree then reveals.
  const previousKey = useRef(viewKey);
  const frame = useRef(0);
  useEffect(() => () => cancelAnimationFrame(frame.current), []);
  useLayoutEffect(() => {
    if (previousKey.current === viewKey) return;
    const fromSearch = previousKey.current.startsWith("search:");
    previousKey.current = viewKey;
    cancelAnimationFrame(frame.current);
    const offset = positions.get(viewKey)?.offset ?? 0;
    const revealIndex = fromSearch ? rows.findIndex(row => row.node.key === selectedKey) : -1;
    frame.current = requestAnimationFrame(() => {
      virtualizer.scrollToOffset(offset);
      if (revealIndex >= 0) virtualizer.scrollToIndex(revealIndex, { align: "auto" });
    });
  }, [viewKey, virtualizer, positions, rows, selectedKey]);

  // A source chosen elsewhere (a deep link, the page, a favourite) is revealed
  // once its branch is open, without moving focus.
  const revealed = useRef<string | null>(null);
  useEffect(() => {
    if (!selectedKey || revealed.current === selectedKey) return;
    const index = rows.findIndex(row => row.node.key === selectedKey);
    if (index < 0) return;
    revealed.current = selectedKey;
    virtualizer.scrollToIndex(index, { align: "auto" });
  }, [selectedKey, rows, virtualizer]);

  const focusRow = (index: number) => {
    const bounded = Math.max(0, Math.min(rows.length - 1, index));
    virtualizer.scrollToIndex(bounded, { align: "auto" });
    setActiveKey(rows[bounded]?.node.key ?? null);
    requestAnimationFrame(() => scroll.current?.querySelector<HTMLButtonElement>(`[data-row="${bounded}"]`)?.focus());
  };
  const keyboard = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const row = rows[index]!;
    const movements: Record<string, number> = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: rows.length - 1 };
    if (event.key in movements) {
      event.preventDefault(); focusRow(movements[event.key]!);
    } else if (event.key === "ArrowRight" && row.expandable) {
      event.preventDefault();
      if (row.expanded) focusRow(index + 1);
      else onToggle?.(row);
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      if (row.expanded) { onToggle?.(row); return; }
      for (let parent = index - 1; parent >= 0; parent -= 1) {
        if (rows[parent]!.depth < row.depth) { focusRow(parent); return; }
      }
    }
  };
  // One tab stop: the row last focused, else the selected row, else the first one shown.
  const shown = items.map(item => rows[item.index]!.node.key);
  const tabbable = [activeKey, selectedKey].find(key => key && shown.includes(key)) ?? shown[0];

  return <div className="ex-list-scroll" ref={scroll} onScroll={(event) => {
    if (positions.size > 256 && !positions.has(viewKey)) positions.delete(positions.keys().next().value!);
    positions.set(viewKey, { offset: event.currentTarget.scrollTop });
  }}>
    <ul key={viewKey} className={`ex-list${search ? " is-search" : ""}`} aria-label={search ? "Search results" : "Catalogue items"}
      style={{ height: virtualizer.getTotalSize() }}>
      {items.map((item) => {
        const row = rows[item.index]!;
        const node = row.node;
        const indicator = isReadingLeaf(node) ? readingState(node, activity, liveStatus, now, watchers)
          : node.kind === "connection" ? brokerProblem(activity?.runtime, node.connectionId) : undefined;
        const descriptionId = `${activityId}-${item.index}`;
        const selected = selectedKey === node.key;
        const root = row.depth === 0 && !search ? rootRow?.(row) : undefined;
        return <li key={item.key} data-index={item.index} ref={virtualizer.measureElement} aria-level={row.depth + 1}
          style={{ position: "absolute", width: "100%", transform: `translateY(${item.start}px)` }}>
          <div className={`ex-row-container${selected ? " is-selected" : ""}${root ? " is-root" : ""}`} style={{ "--ex-depth": row.depth } as CSSProperties} data-tone={root?.tone}>
            {row.expandable && onToggle
              ? <button type="button" className="ex-disclosure" tabIndex={-1} aria-expanded={row.expanded}
                aria-label={`${row.expanded ? "Collapse" : "Expand"} ${row.label}`} onClick={() => onToggle(row)}>
                <ChevronRight size={14} aria-hidden="true" />
              </button>
              : <span className="ex-disclosure" aria-hidden="true" />}
            {root && <span className="ex-row-mark">{root.mark}</span>}
            <button type="button" className={`ex-row${selected ? " is-selected" : ""}`} data-row={item.index}
              tabIndex={node.key === tabbable ? 0 : -1}
              aria-current={selected ? "true" : undefined}
              aria-expanded={row.expandable && onToggle ? row.expanded : undefined}
              aria-label={`${row.label}${row.anomalies ? `, ${row.anomalies === 1 ? "1 anomaly" : `${row.anomalies} anomalies`}` : ""}${node.children.length ? ", open" : ", preview"}`}
              aria-describedby={root?.meta || (indicator && !root) ? descriptionId : undefined}
              title={row.path} onClick={() => { setActiveKey(node.key); onOpen(node); }} onKeyDown={(event) => keyboard(event, item.index)}
              onFocus={() => setActiveKey(node.key)}>
              {root ? null : indicator && <span className="ex-row-icon"><SourceDot {...indicator} />
                <span id={descriptionId} className="ex-sr-only">{indicator.label}</span></span>}
              <span className="ex-row-text"><span className="ex-row-label">{row.label}</span>
                {row.detail && <span className="ex-row-detail">{row.detail}</span>}
                {root?.meta && <span id={descriptionId} className="ex-row-meta">{root.meta}</span>}
              </span>
              {!!row.anomalies && <AnomalyCount count={row.anomalies} />}
            </button>
            {root?.actions && <div className="ex-row-actions">{root.actions}</div>}
          </div>
        </li>;
      })}
    </ul>
    {!rows.length && <div className="ex-list-empty"><p>{emptyMessage}</p>
      {emptyAction && <button type="button" className="ex-empty-action" onClick={emptyAction.onClick}>{emptyAction.label}</button>}
    </div>}
  </div>;
}
