import { useCallback, useState, type SetStateAction } from "react";

const drafts = new Map<string, unknown>();

export function navigationDraft<T>(key: string, initial: () => T): T {
  if (!drafts.has(key)) drafts.set(key, initial());
  return drafts.get(key) as T;
}

export function rememberNavigation(key: string, value: unknown) { drafts.set(key, value); }

export const clearNavigationDrafts = () => {
  drafts.clear();
  draftOwner = null;
  try {
    sessionStorage.removeItem(OWNER_KEY);
  } catch { /* Storage can be unavailable in private or embedded contexts. */ }
};

// The member whose work the drafts hold. They survive the end of a sign-in, so
// signing in again picks the work up, and are dropped when someone else signs in.
const OWNER_KEY = "off-key:draft-owner";
let draftOwner: string | null = null;

/** Keep the drafts for this member, or drop them when they belong to someone else. */
export function claimNavigationDrafts(memberId: number) {
  const member = String(memberId);
  let owner = draftOwner;
  try { owner ??= sessionStorage.getItem(OWNER_KEY); } catch { /* Memory still knows the owner. */ }
  if (owner !== null && owner !== member) clearNavigationDrafts();
  draftOwner = member;
  try { sessionStorage.setItem(OWNER_KEY, member); } catch { /* Ownership stays in memory. */ }
}

/** Account-prefixed keys retain form state during navigation, in memory only. */
export function useNavigationDraft<T>(key: string | undefined, initial: T | (() => T)) {
  const [value, setValue] = useState<T>(() => key ? navigationDraft(key, () => typeof initial === "function" ? (initial as () => T)() : initial)
    : typeof initial === "function" ? (initial as () => T)() : initial);
  const update = useCallback((next: SetStateAction<T>) => {
    setValue(previous => {
      const result = typeof next === "function" ? (next as (current: T) => T)(previous) : next;
      if (key) drafts.set(key, result);
      return result;
    });
  }, [key]);
  return [value, update] as const;
}
