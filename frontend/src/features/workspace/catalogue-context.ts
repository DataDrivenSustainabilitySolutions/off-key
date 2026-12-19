import { createContext, useContext, type Dispatch, type RefObject, type SetStateAction } from "react";
import type { useSystemDocument } from "@/domain/system/useSystemDocument";
import type { SystemEntityKind, SystemDocument, SystemGroup } from "@/types/system";
import type { SystemLiveTelemetry } from "@/domain/system/systemLiveTelemetry";
import type { ReadingHistoryCache } from "@/domain/readings/readingHistoryCache";
import type { ExplorerNode, NavigationIndex } from "@/domain/system/navigationIndex";
import type { ExplorerPreferences, SidebarSection } from "./preferences";
import type { Favourite, FavouriteKind } from "./favourites";
import type { ListPosition } from "./ExplorerList";
import type { SourceTab } from "./catalogue-navigation";

export type CatalogueDialog = { kind: "editor"; entityKind: SystemEntityKind; id?: string; key: number } | null;

export type CatalogueContextValue = {
  system: ReturnType<typeof useSystemDocument>;
  document: SystemDocument;
  index: NavigationIndex;
  selected?: ExplorerNode;
  selectionRequested: boolean;
  selectionMissing: boolean;
  streamIds?: string[];
  liveStreamIds: string[];
  /** Live-only readings on the selection's brokers; the preview subscribes to all of them. */
  previewStreamIds: string[];
  /** Brokers connected live from the Sources overview; they stay in the live scope beside the selection. */
  telemetry: SystemLiveTelemetry;
  history: ReadingHistoryCache;
  preferences: ExplorerPreferences;
  setPreferences: Dispatch<SetStateAction<ExplorerPreferences>>;
  stored: boolean;
  /** Catalogue branches open in the sidebar tree. Opening one never changes the selected source. */
  expanded: ReadonlySet<string>;
  setExpanded: (key: string, open: boolean) => void;
  collapseAll: () => void;
  /** The shared collection the sidebar tree is narrowed to. Choosing one does not change the selected source either. */
  collection?: SystemGroup;
  showCollection: (id: string | null) => void;
  sectionOpen: (section: SidebarSection) => boolean;
  setSectionOpen: (section: SidebarSection, open: boolean) => void;
  query: string;
  setQuery: (value: string) => void;
  positions: Map<string, ListPosition>;
  selectSource: (node?: ExplorerNode | null, options?: { tab?: SourceTab }) => void;
  sectionHref: (path: string) => string;
  /** The signed-in member's favourites, from the server. */
  favourites: Favourite[];
  toggleFavourite: (kind: FavouriteKind, id: string) => void;
  /** Why favourites could not be loaded or saved, if they could not. */
  favouritesError: string;
  editingLocked: boolean;
  setEditingLocked: Dispatch<SetStateAction<boolean>>;
  dialog: CatalogueDialog;
  dialogOrigin: RefObject<HTMLElement | null>;
  openEditor: (kind: SystemEntityKind, id?: string) => void;
  closeDialog: () => void;
};

export const CatalogueContext = createContext<CatalogueContextValue | null>(null);
export const useOptionalCatalogue = () => useContext(CatalogueContext);
export function useCatalogue() {
  const context = useOptionalCatalogue();
  if (!context) throw new Error("Catalogue content must be rendered inside the application workspace.");
  return context;
}
