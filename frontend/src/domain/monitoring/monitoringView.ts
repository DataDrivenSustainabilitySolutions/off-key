/**
 * The monitoring workspace's URL contract. Every view transition lives here so
 * the keys one screen clears cannot drift from the keys another screen reads.
 * Each builder returns a new URLSearchParams and leaves its input untouched.
 */

/** Keys that describe the open view; a reset clears them all. */
const VIEW_KEYS = ["entity", "reading", "broker", "topic", "service", "tab", "stream"] as const;

/** Remembered monitoring URL, restored when navigating back to the workspace. */
export const monitoringNavigationKey = (userId: string | number | null | undefined) => `monitoring:${userId}:url`;

const edit = (params: URLSearchParams, change: (next: URLSearchParams) => void) => {
  const next = new URLSearchParams(params);
  change(next);
  return next;
};
const drop = (next: URLSearchParams, keys: readonly string[]) => keys.forEach(key => next.delete(key));

/** Clear the open view, keep the catalogue selection, then apply `view`. */
export const resetView = (params: URLSearchParams, sourceKey?: string, view?: Record<string, string | undefined>) =>
  edit(params, next => {
    drop(next, VIEW_KEYS);
    if (sourceKey) next.set("source", sourceKey);
    Object.entries(view ?? {}).forEach(([key, value]) => { if (value) next.set(key, value); });
  });

/** Evidence keeps its stream; other tabs only keep one they are given. */
export const chooseTab = (params: URLSearchParams, tab: string, streamId?: string) =>
  edit(params, next => {
    next.set("tab", tab);
    if (streamId) next.set("stream", streamId);
    else if (tab !== "evidence") next.delete("stream");
  });
