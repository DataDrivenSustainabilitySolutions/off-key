import { useCallback, useState } from "react";
import { Bot, Trash2 } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import { Breadcrumb } from "@/components/Breadcrumb";
import { useConfirm } from "@/hooks/use-confirm";
import { useDetailDocumentTitle } from "@/hooks/use-document-title";
import { usePollingLoop } from "@/hooks/use-polling";
import { getErrorMessage } from "@/lib/errors";
import type { EntryCreate, InvestigationEntry, InvestigationView } from "@/types/dojo.generated";
import { dojoApi } from "./api";
import { InvestigationCase } from "./InvestigationCase";
import { InvestigationEvidence } from "./InvestigationEvidence";
import { KIND, READING, STATUS, VERDICT, caseTally, latestConclusion, lateProtocols, type ReviewVerdict } from "./investigations";
import { formatInstant, formatShortDate } from "./model";

const POLL_MS = 15_000;

function Byline({ entry }: { entry: InvestigationEntry }) {
  return <span className="dj-entry-by">
    {entry.by_agent && <Bot size={13} aria-label="Agent" />}{entry.author} ·{" "}
    <time dateTime={entry.created_at} title={formatInstant(entry.created_at)}>{formatInstant(entry.created_at)}</time>
  </span>;
}

function Entry({ entry, late }: { entry: InvestigationEntry; late: boolean }) {
  const tone = entry.kind === "case" ? entry.reading : entry.kind === "review" ? entry.verdict : undefined;
  return <li className={`dj-entry dj-entry--${entry.kind}`} id={`entry-${entry.position}`}>
    <div className="dj-entry-head">
      <span className="dj-entry-kind">{KIND[entry.kind]}</span>
      {entry.kind === "case" && entry.reading && <span className={`dj-tag dj-tag--${tone}`}>{READING[entry.reading]}</span>}
      {entry.kind === "review" && entry.verdict && <span className={`dj-tag dj-tag--${tone}`}>{VERDICT[entry.verdict]}</span>}
      <Byline entry={entry} />
    </div>
    {late && <p className="dj-entry-warn">Written after the first evidence, so it may describe results rather than plan them.</p>}
    <p className="dj-entry-text">{entry.text}</p>
    {entry.kind === "evidence" && <InvestigationEvidence entry={entry} />}
    {entry.kind === "case" && <>
      <p className="dj-help">From {formatInstant(entry.start_at!)} to {formatInstant(entry.end_at!)}</p>
      <InvestigationCase entry={entry} />
    </>}
    {entry.kind === "conclusion" && entry.proposal_id && <p className="dj-help">The changed method waits as a pipeline proposal
      under Proposals on the Monitoring page, for a member to decide.</p>}
  </li>;
}

/** Each case's reading as one bar, so a reviewer sees at a glance how the evidence leans. */
function CaseBar({ record }: { record: InvestigationEntry[] }) {
  const tally = caseTally(record);
  const total = tally.supports + tally.contradicts + tally.unclear;
  if (!total) return null;
  const parts = (["supports", "contradicts", "unclear"] as const).filter(reading => tally[reading]);
  return <div className="dj-case-bar" role="img"
    aria-label={parts.map(reading => `${tally[reading]} ${READING[reading].toLowerCase()}`).join(", ")}>
    <div className="dj-case-bar-track">{parts.map(reading =>
      <span key={reading} className={`dj-tag--${reading}`} style={{ flexGrow: tally[reading] }} />)}</div>
    <p className="dj-help">{total} {total === 1 ? "case" : "cases"}: {parts.map(reading =>
      `${tally[reading]} ${READING[reading].toLowerCase()}`).join(", ")}</p>
  </div>;
}

function AddEntry({ id, canReview, onAdded }: { id: string; canReview: boolean; onAdded: (view: InvestigationView) => void }) {
  const [text, setText] = useState("");
  const [verdict, setVerdict] = useState<ReviewVerdict | "note">(canReview ? "accept" : "note");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submit = async () => {
    setBusy(true); setError("");
    const entry: EntryCreate = verdict === "note" ? { kind: "note", text: text.trim() } : { kind: "review", text: text.trim(), verdict };
    try { onAdded(await dojoApi.addEntry(id, entry)); setText(""); }
    catch (reason) { setError(getErrorMessage(reason)); }
    finally { setBusy(false); }
  };
  return <form className="dj-section dj-entry-form" aria-label={canReview ? "Review" : "Add a note"}
    onSubmit={event => { event.preventDefault(); if (text.trim() && !busy) void submit(); }}>
    <h2>{canReview ? "Review the conclusion" : "Add a note"}</h2>
    {canReview && <div className="dj-choices" role="radiogroup" aria-label="Verdict">
      {(["accept", "question", "reject", "note"] as const).map(item => <label key={item}>
        <input type="radio" name="verdict" value={item} checked={verdict === item} onChange={() => setVerdict(item)} />
        {item === "note" ? "Only a note" : item === "accept" ? "Accept" : item === "question" ? "Question" : "Reject"}</label>)}
    </div>}
    <label className="dj-field">{verdict === "note" ? "Note" : "Why"}<textarea maxLength={8000} value={text} disabled={busy}
      onChange={event => setText(event.target.value)} /></label>
    {error && <p className="dj-error" role="alert">{error}</p>}
    <button type="submit" className="dj-primary" disabled={busy || !text.trim()}>
      {busy ? "Adding…" : verdict === "note" ? "Add note" : "Add review"}</button>
    <p className="dj-help">Entries cannot be changed or removed once added.</p>
  </form>;
}

/**
 * One investigation as a member reviews it: the question, the conclusion and how the cases lean, then the whole record in
 * the order it was written, each experiment and case drawn where it can be.
 */
export function InvestigationPage({ id, listHref, onDeleted }: { id: string; listHref: string; onDeleted: () => void }) {
  const { can } = useAuth();
  const editable = can("use_dojo");
  const navigate = useNavigate();
  const [view, setView] = useState<InvestigationView | null>(null);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [confirm, confirmation] = useConfirm();
  useDetailDocumentTitle(view?.question ?? "Investigation", "Designs");
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const next = await dojoApi.investigation(id, signal);
      if (!signal.aborted) { setView(next); setError(""); }
    } catch (reason) {
      if (!signal.aborted) setError(getErrorMessage(reason));
    }
  }, [id]);
  const { reload } = usePollingLoop(load, { startImmediately: true, intervalMs: POLL_MS, schedule: "after-completion",
    pauseWhenHidden: true, resumeOnVisible: true });
  const back = [{ label: "Designs", onClick: () => navigate("/designs") }, { label: "Investigations", onClick: () => navigate(listHref) }];
  if (!view) return <section className="dj-page">
    <Breadcrumb steps={back} current="Investigation" />
    {error ? <p className="ex-banner ex-error" role="alert">{error}<button onClick={() => void reload()}>Retry</button></p>
      : <p className="dj-loading" role="status">Loading investigation…</p>}
  </section>;
  const remove = async () => {
    if (!await confirm({ title: "Delete this investigation?", description: "Its whole record goes with it; the experiments and runs it cites stay. This cannot be undone.",
      confirmLabel: "Delete investigation", destructive: true })) return;
    try { await dojoApi.deleteInvestigation(id); onDeleted(); }
    catch (reason) { setActionError(getErrorMessage(reason)); }
  };
  const conclusion = latestConclusion(view.record);
  const late = lateProtocols(view.record);
  const status = STATUS[view.status];
  return <section className="dj-page dj-detail" aria-label={`Investigation: ${view.question}`}>
    <Breadcrumb steps={back} current={view.question} />
    <div className="dj-detail-header">
      <div><h1>{view.question}</h1>
        <p className="dj-meta"><span className={`dj-status dj-status--${view.status}`}>{status.label}</span>{" "}
          {view.created_by_agent ? `Opened by agent ${view.created_by_agent}` : "Opened by a member"} on {formatShortDate(view.created_at)}</p>
        {view.context && <p className="dj-entry-text">{view.context}</p>}</div>
      {editable && <div className="dj-detail-actions">
        <button type="button" className="dj-action" aria-label="Delete investigation" title="Delete investigation"
          onClick={() => void remove()}><Trash2 size={15} /></button></div>}
    </div>
    {actionError && <p className="dj-error" role="alert">{actionError}</p>}
    {error && <p className="ex-banner ex-error" role="alert">{error}</p>}
    <p className="dj-help">{status.help}</p>
    {conclusion && <section className="dj-conclusion" aria-label="Latest conclusion">
      <h2>Conclusion <a href={`#entry-${conclusion.position}`} className="dj-muted">entry {conclusion.position}</a></h2>
      <p className="dj-entry-text">{conclusion.text}</p>
    </section>}
    <CaseBar record={view.record} />
    <section className="dj-section" aria-label="Record">
      <div className="dj-section-head"><h2>Record <span className="dj-muted">in the order it was written</span></h2></div>
      {view.record.length === 0 ? <p className="dj-help">Nothing has been written yet.</p>
        : <ol className="dj-record">{view.record.map(entry => <Entry key={entry.id} entry={entry} late={late.has(entry.id)} />)}</ol>}
    </section>
    {editable && <AddEntry id={id} canReview={!!conclusion} onAdded={setView} />}
    {confirmation}
  </section>;
}
