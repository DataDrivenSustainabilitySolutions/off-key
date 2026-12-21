import type { PromotionView } from "@/types/api.generated";
import type { ComponentStage, PromotionTarget } from "./graph";

/** Download a component's Rust source file so it can be audited or shared offline. */
export function downloadComponentSource(name: string, source: string) {
  const safe = name.toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-|-$/g, "") || "component";
  const url = URL.createObjectURL(new Blob([source], { type: "text/x-rust;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `${safe}.rs`;
  link.click();
  URL.revokeObjectURL(url);
}

export function hasWaitingReview(promotions?: PromotionView[]): boolean {
  return Boolean(promotions?.some(item => item.state === "waiting"));
}

export function stageLabel(
  stage: ComponentStage,
  reviewedFor: PromotionTarget[] = [],
  promotions: PromotionView[] = [],
): string {
  if (hasWaitingReview(promotions)) return "Waiting review";
  if (stage === "live") return "Live";
  if (stage === "reviewed") {
    if (reviewedFor.includes("live")) return "Reviewed (live)";
    if (reviewedFor.includes("shadow")) return "Reviewed (shadow)";
    return "Reviewed";
  }
  return stage === "tested" ? "Tested" : "Draft";
}
