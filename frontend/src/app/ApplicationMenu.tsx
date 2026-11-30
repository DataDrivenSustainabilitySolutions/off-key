import { useRef, useState, type ReactElement } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { memberInitials } from "@/lib/utils";
import { useSettingsNavigation, type SettingsSection } from "@/lib/settings-navigation";
import { loginHref } from "@/auth/login-navigation";
import { DEMO_VISITOR } from "@/auth/demo";
import { DemoSources } from "./DemoSources";

type Props = {
  trigger?: ReactElement;
  side?: "top" | "bottom";
  align?: "start" | "end";
  /** Called as a settings section opens, before the overlay takes focus. */
  onSettings?: () => void;
};

const items = [
  { section: "account", label: "Account" },
  { section: "preferences", label: "Preferences" },
  { section: "catalogue", label: "Catalogue" },
  { section: "status", label: "System status" },
] as const satisfies ReadonlyArray<{ section: SettingsSection; label: string}>;

/** The account menu; each settings entry opens the settings overlay above the current page. */
export function ApplicationMenu({ trigger, side = "bottom", align = "end", onSettings }: Props) {
  const { isAuthenticated, isGuest, member, logout } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const settings = useSettingsNavigation();
  const menuTrigger = useRef<HTMLButtonElement>(null);
  const openingSettings = useRef(false);
  const [sourcesOpen, setSourcesOpen] = useState(false);

  if (!isAuthenticated && !isGuest) {
    return <Button asChild size="sm"><Link to="/login">Sign in</Link></Button>;
  }

  return <><DropdownMenu>
    <DropdownMenuTrigger asChild ref={menuTrigger}>
      {trigger ?? <button className="app-menu-trigger app-avatar-trigger" aria-label={isGuest ? "Demo menu" : "Account menu"} title={member?.email}>
        <span className="app-avatar" aria-hidden="true">{isGuest ? DEMO_VISITOR.initials : memberInitials(member?.email)}</span>
      </button>}
    </DropdownMenuTrigger>
    <DropdownMenuContent side={side} align={align} sideOffset={8} className="app-popover app-menu z-[90]"
      onCloseAutoFocus={event => {
        // Let the settings overlay take focus as the menu closes.
        if (openingSettings.current) {
          event.preventDefault();
          openingSettings.current = false;
        }
      }}>
      {member && <p className="app-menu-account" title={member.email}>{member.email}</p>}
      {isGuest && <p className="app-menu-account">{DEMO_VISITOR.name} · Read only</p>}
      {isGuest && <DropdownMenuItem className="app-menu-item" aria-haspopup="dialog" onSelect={() => {
        openingSettings.current = true;
        setSourcesOpen(true);
      }}>Data sources</DropdownMenuItem>}
      {items.filter(({ section }) => !isGuest || section === "preferences" || section === "catalogue").map(({ section, label }) => (
        <DropdownMenuItem key={section} className="app-menu-item" aria-haspopup="dialog" onSelect={() => {
          openingSettings.current = true;
          onSettings?.();
          settings.open(section, menuTrigger.current);
        }}>{label}</DropdownMenuItem>
      ))}
      <div role="separator" className="app-menu-separator" />
      {isGuest ? <DropdownMenuItem asChild className="app-menu-item"><Link to={loginHref(location)}>Admin sign in</Link></DropdownMenuItem>
        : <DropdownMenuItem className="app-menu-item" onSelect={() => {
        logout();
        navigate("/login", { replace: true });
      }}>Sign out</DropdownMenuItem>}
    </DropdownMenuContent>
  </DropdownMenu><DemoSources open={sourcesOpen} onOpenChange={setSourcesOpen} returnFocus={() => menuTrigger.current?.focus()} /></>;
}
