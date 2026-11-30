import { useEffect, useRef } from "react";
import type { BusyState } from "@/components/BusyOverlay";

/**
 * Locks the element `ref` is put on while a busy state covers it. Its children stay its direct
 * children, so its layout and styles are untouched; while covered each of them is inert, and only the
 * overlay (rendered last, as `BusyOverlay`) takes focus and clicks. The element needs `position:
 * relative`, which the `busy-area` class gives.
 */
export function useBusyArea<E extends HTMLElement>(state: BusyState | undefined) {
  const ref = useRef<E>(null);
  const covered = !!state;
  useEffect(() => {
    for (const child of ref.current?.children ?? [])
      if (!child.classList.contains("busy-overlay")) child.toggleAttribute("inert", covered);
  });
  return { ref, "aria-busy": (covered && (state.tone ?? "busy") === "busy") || undefined };
}
