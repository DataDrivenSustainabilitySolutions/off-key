import { useAuth } from "@/auth/AuthContext";

/** Members with the Dojo permission and public guests can inspect datasets. */
export function useDojoAccess() {
  const { can, isGuest } = useAuth();
  return isGuest || can("use_dojo");
}

/** Anyone who can manage monitors, use Dojo datasets, or browse as a guest can open Designs. */
export function useDesignsAccess() {
  const { can, isGuest } = useAuth();
  return isGuest || can("use_dojo") || can("manage_monitors");
}
