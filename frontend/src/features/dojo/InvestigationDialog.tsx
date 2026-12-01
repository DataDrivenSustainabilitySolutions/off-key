import { useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { Button } from "@/components/ui/button";
import { getErrorMessage } from "@/lib/errors";
import type { InvestigationView } from "@/types/dojo.generated";
import { dojoApi } from "./api";

/** Ask a question for agents and members to answer with evidence. */
export function InvestigationDialog({ open, onOpenChange, onCreated }: {
  open: boolean; onOpenChange: (open: boolean) => void; onCreated: (investigation: InvestigationView) => void;
}) {
  const [question, setQuestion] = useState("");
  const [context, setContext] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const close = (next: boolean) => {
    if (!next) { setQuestion(""); setContext(""); setError(""); }
    onOpenChange(next);
  };
  const submit = async () => {
    setBusy(true); setError("");
    try {
      const made = await dojoApi.createInvestigation({ question: question.trim(), context: context.trim() });
      close(false);
      onCreated(made);
    } catch (reason) {
      setError(getErrorMessage(reason));
    } finally {
      setBusy(false);
    }
  };
  return <Dialog.Root open={open} onOpenChange={next => { if (!busy) close(next); }}>
    <Dialog.Portal><Dialog.Overlay className="ex-dialog-overlay" />
      <Dialog.Content className="ex-dialog dj-dialog">
        <Dialog.Title>Ask a question</Dialog.Title>
        <Dialog.Description className="dj-help">An investigation keeps how a question was answered: the plan, the evidence, the
          moments someone judged, and a conclusion you review. Give an agent its id to work on it.</Dialog.Description>
        <form onSubmit={event => { event.preventDefault(); if (question.trim() && !busy) void submit(); }}>
          <label className="dj-field">Question<input required maxLength={300} value={question} disabled={busy}
            onChange={event => setQuestion(event.target.value)} /></label>
          <label className="dj-field">What is known already <small>(optional)</small><textarea maxLength={4000} value={context}
            disabled={busy} onChange={event => setContext(event.target.value)} /></label>
          {error && <p className="dj-error" role="alert">{error}</p>}
          <div className="ex-dialog-actions">
            <Button type="button" variant="outline" disabled={busy} onClick={() => close(false)}>Cancel</Button>
            <Button type="submit" disabled={busy || !question.trim()}>{busy ? "Opening…" : "Open investigation"}</Button>
          </div>
        </form>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
