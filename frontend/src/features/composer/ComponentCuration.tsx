import { useState } from "react";
import { Check, Clock, Download, ShieldCheck, X } from "lucide-react";
import { getErrorMessage } from "@/lib/errors";
import type { PromotionView, ReviewDecision, ReviewRequest } from "@/types/api.generated";
import { downloadComponentSource } from "./curation";
import type { ComponentStage, PromotionTarget } from "./graph";

export function ExportSourceButton({ name, source, className }: { name: string; source: string; className?: string }) {
  return <button
    type="button"
    className={className}
    onClick={() => downloadComponentSource(name, source)}
  >
    <Download size={13} aria-hidden="true" />
    <span>Export .rs</span>
  </button>;
}

/** Human review and promotion controls for a built library component. */
export function ComponentCuration({
  componentId,
  stage,
  reviewedFor,
  promotions,
  canCurate,
  requestReview,
  decideReview,
  onChanged,
}: {
  componentId: string;
  stage: ComponentStage;
  reviewedFor: PromotionTarget[];
  promotions: PromotionView[];
  canCurate: boolean;
  requestReview: (id: string, payload: ReviewRequest) => Promise<PromotionView>;
  decideReview: (id: string, promotionId: number, decision: ReviewDecision) => Promise<PromotionView>;
  onChanged: () => void | Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const waiting = promotions.filter(item => item.state === "waiting");
  const waitingTargets = new Set(waiting.map(item => item.target).filter((item): item is PromotionTarget => Boolean(item)));
  const declined = promotions.filter(item => item.state === "declined").slice(-1)[0];

  const canRequestShadow = canCurate
    && stage !== "draft"
    && stage !== "live"
    && !reviewedFor.includes("shadow")
    && !waitingTargets.has("shadow");
  const canRequestLive = canCurate
    && stage !== "draft"
    && stage !== "live"
    && !reviewedFor.includes("live")
    && !waitingTargets.has("live");

  if (!waiting.length && !canRequestShadow && !canRequestLive && !declined) return null;

  const submitRequest = async (target: PromotionTarget) => {
    setBusy(true);
    setError("");
    try {
      await requestReview(componentId, { target });
      await onChanged();
    } catch (reason) {
      setError(getErrorMessage(reason));
    } finally {
      setBusy(false);
    }
  };

  const submitDecision = async (promotionId: number, decision: "approve" | "decline") => {
    setBusy(true);
    setError("");
    try {
      const trimmed = note.trim();
      await decideReview(componentId, promotionId, { decision, note: trimmed || null });
      setNote("");
      await onChanged();
    } catch (reason) {
      setError(getErrorMessage(reason));
    } finally {
      setBusy(false);
    }
  };

  return <section className="cp-curation" aria-label="Component review">
    {waiting.map(item => <div key={item.id} className="cp-curation-waiting">
      <p className="cp-curation-heading">
        <Clock size={13} aria-hidden="true" />
        <span>Waiting for {item.target ?? item.to_stage} review (requested by {item.requested_by})</span>
      </p>
      {item.note && <p className="cp-curation-note">{item.note}</p>}
      {canCurate && <>
        <label className="cp-curation-input">
          <span>Review note (optional)</span>
          <input
            type="text"
            value={note}
            onChange={event => setNote(event.target.value)}
            placeholder="Reason for approving or declining"
            disabled={busy}
          />
        </label>
        <div className="cp-curation-actions">
          <button type="button" className="is-primary" disabled={busy} onClick={() => void submitDecision(item.id, "approve")}>
            <Check size={13} aria-hidden="true" />
            <span>Approve {item.target ?? "review"}</span>
          </button>
          <button type="button" className="is-destructive" disabled={busy} onClick={() => void submitDecision(item.id, "decline")}>
            <X size={13} aria-hidden="true" />
            <span>Decline</span>
          </button>
        </div>
      </>}
    </div>)}
    {(canRequestShadow || canRequestLive) && <div className="cp-curation-actions">
      {canRequestShadow && <button type="button" disabled={busy} onClick={() => void submitRequest("shadow")}>
        <ShieldCheck size={13} aria-hidden="true" />
        <span>Request shadow review</span>
      </button>}
      {canRequestLive && <button type="button" disabled={busy} onClick={() => void submitRequest("live")}>
        <ShieldCheck size={13} aria-hidden="true" />
        <span>Request live review</span>
      </button>}
    </div>}
    {declined && !waiting.length && <p className="cp-curation-note">
      Last {declined.target ?? "review"} was declined by {declined.decided_by ?? "a reviewer"}{declined.note ? `: ${declined.note}` : "."}
    </p>}
    {error && <p className="cp-error" role="alert">{error}</p>}
  </section>;
}
