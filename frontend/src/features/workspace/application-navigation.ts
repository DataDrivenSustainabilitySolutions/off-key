import { AlertTriangle, Database, FlaskConical, Home, type LucideIcon } from "lucide-react";

export type ApplicationNavItem = {
  href: string;
  label: string;
  icon: LucideIcon;
  /** Shown only to members who may use it. */
  dojo?: boolean;
};

const monitoring: ApplicationNavItem = { href: "/", label: "Monitoring", icon: Home };
const sources: ApplicationNavItem = { href: "/sources", label: "Sources", icon: Database };

export const workspaceNavItems: ApplicationNavItem[] = [
  monitoring, sources,
  { href: "/anomalies", label: "Reporting", icon: AlertTriangle },
  { href: "/designs", label: "Designs", icon: FlaskConical, dojo: true },
];

/** Where a new monitor starts. */
export const NEW_CHAT_HREF = "/chat";
/** The most readings a chat starts about, as one message may show. */
export const CHAT_READINGS = 64;

export const WORKSPACE_PATHS = workspaceNavItems.map(item => item.href);

export function isActiveApplicationPath(pathname: string, href: string) {
  if (href === "/") return pathname === "/";
  // Device details are opened from Reporting events.
  if (href === "/anomalies" && pathname.startsWith("/details/")) return true;
  return pathname === href || pathname.startsWith(`${href}/`);
}
