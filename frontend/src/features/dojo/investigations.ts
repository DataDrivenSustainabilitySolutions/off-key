import type { InvestigationEntry, InvestigationSummary } from "@/types/dojo.generated";

type InvestigationStatus = InvestigationSummary["status"];
type EntryKind = InvestigationEntry["kind"];
export type CaseReading = NonNullable<InvestigationEntry["reading"]>;
export type ReviewVerdict = NonNullable<InvestigationEntry["verdict"]>;

/** Each status in words, with what it asks of a member. */
export const STATUS: Record<InvestigationStatus, { label: string; help: string }> = {
  open: { label: "Open", help: "Evidence is still being gathered; there is no conclusion yet." },
  concluded: { label: "Waiting for review", help: "There is a conclusion. Read the record and accept, question or reject it." },
  accepted: { label: "Accepted", help: "A member accepted the latest conclusion." },
  questioned: { label: "Questioned", help: "A member asked for more before accepting the latest conclusion." },
  rejected: { label: "Rejected", help: "A member rejected the latest conclusion." },
};

export const KIND: Record<EntryKind, string> = {
  protocol: "Protocol", note: "Note", evidence: "Evidence", case: "Case", conclusion: "Conclusion", review: "Review",
};

export const READING: Record<CaseReading, string> = {
  supports: "Supports the answer", contradicts: "Contradicts the answer", unclear: "Unclear",
};

export const VERDICT: Record<ReviewVerdict, string> = { accept: "Accepted", question: "Questioned", reject: "Rejected" };

/** How many cases support, contradict or leave the answer unclear, for a bar a reviewer reads at a glance. */
export function caseTally(record: InvestigationEntry[]): Record<CaseReading, number> {
  const tally = { supports: 0, contradicts: 0, unclear: 0 };
  for (const item of record) if (item.kind === "case" && item.reading) tally[item.reading] += 1;
  return tally;
}

/** Protocol entries written after the first evidence or case: the plan came after the results it plans. */
export function lateProtocols(record: InvestigationEntry[]): Set<string> {
  const first = record.find(item => item.kind === "evidence" || item.kind === "case")?.position;
  return new Set(first == null ? [] : record.filter(item => item.kind === "protocol" && item.position > first).map(item => item.id));
}

/** The conclusion a review judges: the latest one. */
export function latestConclusion(record: InvestigationEntry[]) {
  return [...record].reverse().find(item => item.kind === "conclusion");
}
