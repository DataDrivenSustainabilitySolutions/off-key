import { useCallback, useMemo, useState } from "react";
import { getErrorMessage } from "@/lib/errors";
import { LOCALE } from "@/lib/locale";
import type { DojoDeletionResult } from "@/types/dojo.generated";

/** A column a list can be ordered by, with how to read its value from a row. */
export type SortColumn<Row> = { id: string; value: (row: Row) => string | number };
export type SortOrder = { column: string; descending: boolean };

/** Rows in the chosen order; text compares by locale, numbers by size, equal rows keep their order. */
export function sortRows<Row>(rows: Row[], columns: SortColumn<Row>[], order: SortOrder): Row[] {
  const column = columns.find(item => item.id === order.column);
  if (!column) return rows;
  const sign = order.descending ? -1 : 1;
  return rows.map((row, index) => ({ row, index })).sort((a, b) => {
    const left = column.value(a.row); const right = column.value(b.row);
    const difference = typeof left === "number" && typeof right === "number" ? left - right
      : String(left).localeCompare(String(right), LOCALE, { numeric: true, sensitivity: "base" });
    return difference * sign || a.index - b.index;
  }).map(item => item.row);
}

/** The next order after a header is pressed: a new column starts with its natural direction, the same one flips. */
export function nextOrder(order: SortOrder, column: string, descendingFirst: boolean): SortOrder {
  return order.column === column ? { column, descending: !order.descending } : { column, descending: descendingFirst };
}

/** Ids chosen in a list. Ids that left the list drop out on their own. */
export function useSelection(ids: string[]) {
  const [chosen, setChosen] = useState<ReadonlySet<string>>(new Set());
  const present = useMemo(() => new Set(ids.filter(id => chosen.has(id))), [ids, chosen]);
  return {
    chosen: present,
    toggle: (id: string, on: boolean) => setChosen(previous => {
      const next = new Set(previous);
      if (on) next.add(id); else next.delete(id);
      return next;
    }),
    setAll: (some: string[], on: boolean) => setChosen(previous => {
      const next = new Set(previous);
      for (const id of some) if (on) next.add(id); else next.delete(id);
      return next;
    }),
    clear: () => setChosen(new Set()),
  };
}

const NONE: ReadonlySet<string> = new Set();

/**
 * Deletes several list items in one request. They leave the list as soon as
 * the member confirms; the ones the server refuses come back, named with the
 * reason, and the rest stay out for good, whatever an older load still holds.
 */
export function useBulkDelete(reload: () => Promise<void>) {
  const [gone, setGone] = useState(NONE);
  const [error, setError] = useState("");
  const remove = useCallback(async (items: { id: string; name: string }[], request: () => Promise<DojoDeletionResult>) => {
    const ids = items.map(item => item.id);
    const restore = (back: Iterable<string>) => setGone(previous => {
      const next = new Set(previous);
      for (const id of back) next.delete(id);
      return next;
    });
    setError("");
    setGone(previous => new Set([...previous, ...ids]));
    try {
      const { refused } = await request();
      restore(refused.map(item => item.id));
      if (refused.length) {
        const names = new Map(items.map(item => [item.id, item.name]));
        setError(`${refused.length} could not be deleted. `
          + refused.map(item => `${names.get(item.id) ?? item.id}: ${item.reason}`).join(" "));
      }
    } catch (reason) {
      restore(ids);
      setError(getErrorMessage(reason));
    }
    await reload();
  }, [reload]);
  const kept = useCallback(<Row extends { id: string }>(rows: Row[]) => gone.size ? rows.filter(row => !gone.has(row.id)) : rows, [gone]);
  return { kept, remove, error };
}
