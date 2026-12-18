import type { Ref } from "react";
import { X } from "lucide-react";
import { WORKSPACE_PATHS } from "@/features/workspace/application-navigation";
import { useCatalogue } from "@/features/workspace/catalogue-context";
import { RecentConversations } from "@/features/conversations/RecentConversations";
import { SavedNavigation } from "@/features/workspace/SavedNavigation";
import { SidebarFooter } from "./SidebarFooter";
import { SIDEBAR_ID, SidebarToggle } from "./SidebarToggle";
import { WorkspaceNavigation } from "./WorkspaceNavigation";

type Props = {
  /** Hides the desktop sidebar, or closes the mobile drawer. */
  onHide: () => void;
  /** Called once a destination is chosen; the mobile drawer closes then. */
  onNavigate?: () => void;
  drawer?: boolean;
  hideRef?: Ref<HTMLButtonElement>;
};

/**
 * The application's one navigation spine: workspaces at the top, pinned items
 * in the middle, and the account menu at the bottom. The catalogue lives on Sources.
 */
export function AppSidebar({ onHide, onNavigate, drawer, hideRef }: Props) {
  const { sectionHref, selected, selectionMissing } = useCatalogue();
  return <div className="app-sidebar" id={SIDEBAR_ID}>
    <WorkspaceNavigation hrefs={Object.fromEntries(WORKSPACE_PATHS.map(path => [path, sectionHref(path)]))}
      hasSelectedSource={!!selected || selectionMissing} onNavigate={onNavigate}
      toggle={drawer
        ? <button ref={hideRef} type="button" className="app-sidebar-toggle" aria-label="Close navigation" onClick={onHide}><X size={16} aria-hidden="true" /></button>
        : <SidebarToggle ref={hideRef} open onClick={onHide} />} />
    <div className="app-sidebar-body">
      <RecentConversations onNavigate={onNavigate} />
      <SavedNavigation onNavigate={onNavigate} />
    </div>
    <SidebarFooter onNavigate={onNavigate} />
  </div>;
}
