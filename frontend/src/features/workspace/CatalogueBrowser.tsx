import { useEffect, useId, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import * as Popover from "@radix-ui/react-popover";
import { ChevronsDownUp, Folder, ListFilter, Pencil, Search, X } from "lucide-react";
import { AnomalyCount } from "@/components/source-state/SourceDot";
import type { ExplorerNode } from "@/domain/system/navigationIndex";
import type { ReadingActivitySource } from "@/domain/system/readingActivity";
import type { ReadingWatchers } from "@/domain/system/sourceState";
import { ExplorerList, type ListPosition, type RootRowParts } from "./ExplorerList";
import type { CatalogueRow } from "./catalogue-tree";

/** Navigation state that asks the catalogue to focus its search once it renders, as the Ctrl+K shortcut does. */
export const focusCatalogueSearch = () => ({ focusCatalogueSearch: true });
const wantsSearchFocus = (state: unknown) => typeof state === "object" && state !== null && "focusCatalogueSearch" in state;
const SEARCH_LIMIT = 100;

type CollectionChoice = {
  id: string;
  label: string;
  count: number;
  anomalies: number;
  active: boolean;
};

type Props = {
  rows: CatalogueRow[];
  viewKey: string;
  query: string;
  /** The query the rows were found for; it trails `query` while typing. */
  resultsQuery?: string;
  selectedKey: string | null;
  positions: Map<string, ListPosition>;
  loading: boolean;
  /** Why the catalogue could not be loaded, if it could not. */
  error?: string;
  /** The collection the tree is narrowed to. */
  collection?: { label: string; onClear: () => void; onEdit?: () => void };
  /** Collections available to narrow the catalogue tree. */
  collections?: {
    items: CollectionChoice[];
    canEdit: boolean;
    editDisabled: boolean;
    onSelect: (id: string | null) => void;
    onEdit: (id: string) => void;
  };
  onQuery: (value: string) => void;
  onOpen: (node: ExplorerNode) => void;
  onToggle: (row: CatalogueRow) => void;
  onCollapseAll: () => void;
  activity?: ReadingActivitySource;
  watchers?: ReadingWatchers;
  reportedOnly?: boolean;
  onReportedOnlyChange?: (value: boolean) => void;
  emptyMessage?: string;
  emptyAction?: { label: string; onClick: () => void };
  rootRow?: (row: CatalogueRow) => RootRowParts | undefined;
};

const spokenAnomalies = (count: number) => count ? `, ${count === 1 ? "1 anomaly" : `${count} anomalies`}` : "";

/** The catalogue on the Sources page: search and filters, then brokers, devices, topics and readings as a tree. */
export function CatalogueBrowser(props: Props) {
  const { rows, query, selectedKey, positions, reportedOnly = false, collections } = props;
  const [collectionsOpen, setCollectionsOpen] = useState(false);
  const heading = useId();
  const resultsQuery = props.resultsQuery ?? query;
  const searching = !!resultsQuery.trim();
  const search = useRef<HTMLInputElement>(null);
  const location = useLocation();
  const navigate = useNavigate();
  const focusRequested = wantsSearchFocus(location.state);
  useEffect(() => {
    if (!focusRequested) return;
    search.current?.focus();
    search.current?.select();
    void navigate({ pathname: location.pathname, search: location.search }, { replace: true, state: null });
  }, [focusRequested, location.pathname, location.search, navigate]);
  return <nav id="catalogue-browser" className="ex-sidebar source-catalogue" aria-labelledby={heading}>
    <h2 id={heading} className="ex-sr-only">Catalogue</h2>
    <div className="source-catalogue-tools">
      <div className="ex-search"><Search size={14} aria-hidden="true" />
        <input ref={search} type="search" aria-label="Search catalogue" placeholder="Search readings, devices and topics"
          value={query} aria-keyshortcuts="Control+K Meta+K" autoComplete="off" spellCheck={false}
          onChange={(event) => props.onQuery(event.target.value)} onKeyDown={(event) => {
            if (event.key === "ArrowDown") {
              event.preventDefault();
              event.currentTarget.closest("nav")?.querySelector<HTMLButtonElement>("[data-row][tabindex='0']")?.focus();
            }
            if (event.key === "Escape" && query) { event.preventDefault(); event.stopPropagation(); props.onQuery(""); }
          }} />
      </div>
      {collections && collections.items.length > 0 && <Popover.Root open={collectionsOpen} onOpenChange={setCollectionsOpen}>
        <Popover.Trigger asChild>
          <button type="button" className="app-sidebar-tool" aria-label="Filter by collection" title="Filter by collection"
            aria-pressed={!!props.collection}>
            <Folder size={14} aria-hidden="true" />
          </button>
        </Popover.Trigger>
        <Popover.Portal>
          <Popover.Content className="ex-popover app-collection-popover" align="end" sideOffset={6} aria-label="Collections">
            <strong>Collections</strong>
            <button type="button" aria-current={!props.collection ? "true" : undefined} onClick={() => {
              collections.onSelect(null);
              setCollectionsOpen(false);
            }}><span>All sources</span></button>
            {collections.items.map(item => <div key={item.id} className="app-collection-option">
              <button type="button" aria-pressed={item.active} aria-current={item.active ? "true" : undefined}
                aria-label={`Show collection ${item.label}${spokenAnomalies(item.anomalies)}`}
                title={`${item.label}: show its ${item.count} sources in the catalogue`}
                onClick={() => {
                  collections.onSelect(item.active ? null : item.id);
                  setCollectionsOpen(false);
                }}>
                <span>{item.label}</span>
                <AnomalyCount count={item.anomalies} />
              </button>
              {collections.canEdit && <button type="button" className="app-collection-edit" aria-label={`Edit collection ${item.label}`}
                title="Edit collection" disabled={collections.editDisabled} onClick={() => {
                  setCollectionsOpen(false);
                  collections.onEdit(item.id);
                }}>
                <Pencil size={13} aria-hidden="true" />
              </button>}
            </div>)}
          </Popover.Content>
        </Popover.Portal>
      </Popover.Root>}
      {props.onReportedOnlyChange && <button type="button" className="app-sidebar-tool" aria-label="Only readings with data"
        title="Only readings with data" aria-pressed={reportedOnly} onClick={() => props.onReportedOnlyChange?.(!reportedOnly)}>
        <ListFilter size={14} aria-hidden="true" />
      </button>}
      <button type="button" className="app-sidebar-tool" aria-label="Collapse all" title="Collapse all" onClick={props.onCollapseAll}>
        <ChevronsDownUp size={14} aria-hidden="true" />
      </button>
    </div>
    {props.collection && !searching && <div className="app-sidebar-filter">
      <span title={props.collection.label}>In {props.collection.label}</span>
      {props.collection.onEdit && <button type="button" className="app-sidebar-tool" aria-label={`Edit collection ${props.collection.label}`}
        title="Edit collection" onClick={props.collection.onEdit}>
        <Pencil size={13} aria-hidden="true" />
      </button>}
      <button type="button" className="app-sidebar-tool" aria-label="Show every source" title="Show every source" onClick={props.collection.onClear}>
        <X size={14} aria-hidden="true" />
      </button>
    </div>}
    {searching && !props.loading && <p className="ex-search-summary" role="status">
      {rows.length === SEARCH_LIMIT ? "First " : ""}{rows.length} {rows.length === 1 ? "match" : "matches"}
    </p>}
    {props.loading ? <div className="ex-list-empty" role="status">Loading catalogue…</div>
      : props.error ? <div className="ex-list-empty" role="alert">{props.error}</div>
        : <ExplorerList rows={rows} viewKey={props.viewKey} positions={positions} selectedKey={selectedKey}
          onOpen={props.onOpen} onToggle={searching ? undefined : props.onToggle} activity={props.activity} watchers={props.watchers}
          emptyMessage={props.emptyMessage} emptyAction={props.emptyAction} rootRow={searching ? undefined : props.rootRow} />}
    {searching && rows.length === SEARCH_LIMIT && <p className="ex-search-hint">Refine your search to see more matches.</p>}
  </nav>;
}
