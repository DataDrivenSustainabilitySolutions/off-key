import { useState, type RefObject } from "react";
import type { GraphDocument } from "./model";
import { snap } from "./model";
import { addNote, noteBlocker, notesOf, setNoteText } from "./notes";
import type { NoteWriting } from "./PipelineNotes";
import { NODE_SIZE, SNAP_GRID } from "./semantics";
import type { HistoryMode } from "./types";

type Options = {
  surface: RefObject<HTMLDivElement | null>;
  document: GraphDocument;
  readOnly: boolean;
  snapToGrid: boolean;
  onChange: (document: GraphDocument, history?: HistoryMode) => void;
  setFeedback: (message: string) => void;
};

export function useCanvasNotes({
  surface,
  document,
  readOnly,
  snapToGrid,
  onChange,
  setFeedback,
}: Options) {
  // The note being written on the canvas: one of the design's, or a new one that joins it once it says something.
  const [noteWriting, setNoteWriting] = useState<NoteWriting>();
  const notes = notesOf(document);

  /** Start a note at the place a card would take there: as wide as the card, its first line where the card's middle would be. */
  const writeNote = (card: { x: number; y: number }) => {
    if (readOnly) return;
    const blocker = noteBlocker(document);
    setFeedback(blocker ?? "");
    const top = card.y + NODE_SIZE.height / 2 - SNAP_GRID[1];
    if (!blocker) setNoteWriting({ at: { x: card.x, y: snapToGrid ? snap(top) : top } });
  };

  const keepNote = (text: string | undefined, byKey: boolean) => {
    const writing = noteWriting;
    setNoteWriting(undefined);
    if (!writing) return;
    let id = "id" in writing ? writing.id : undefined;
    if (text !== undefined && "id" in writing) {
      const next = setNoteText(document, writing.id, text);
      if (next !== document) onChange(next);
    } else if (text !== undefined && "at" in writing) {
      const added = addNote(document, writing.at, text);
      if (added) onChange(added.document);
      id = added?.id;
    }
    // The keys stay with the note that was written, or with the canvas when there is none.
    if (byKey) requestAnimationFrame(() => {
      const element = surface.current;
      ((id && element?.querySelector<HTMLElement>(`[data-note="${CSS.escape(id)}"]`)) || element)?.focus({ preventScroll: true });
    });
  };

  return {
    notes,
    noteWriting,
    setNoteWriting,
    writeNote,
    keepNote,
  };
}
