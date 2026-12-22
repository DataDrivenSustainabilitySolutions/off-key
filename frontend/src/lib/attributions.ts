import type { DetectorResult } from "@/types/api.generated";

export type SensorAttributionItem = {
  detectorId: string;
  target: string;
  label: string;
  score: number;
  share: number;
  percent: number;
};

/**
 * Extract sorted per-sensor attributions from a row's `detector_results`.
 * Picks the highest-scoring attributed detector when multiple are present so
 * contribution shares stay normalized to 100%.
 */
export function extractSensorAttributions(
  detectorResults: readonly DetectorResult[] | null | undefined,
  labelFor: (target: string) => string = target => target,
): SensorAttributionItem[] {
  if (!detectorResults?.length) return [];
  const attributed = detectorResults.filter(
    detector => Array.isArray(detector.attributions) && detector.attributions.length > 0,
  );
  if (!attributed.length) return [];
  const primary = attributed.reduce((best, current) =>
    (current.score ?? -Infinity) > (best.score ?? -Infinity) ? current : best,
  );
  return [...(primary.attributions ?? [])]
    .sort((a, b) => b.share - a.share || b.score - a.score)
    .map(item => ({
      detectorId: primary.detector_id,
      target: item.target,
      label: labelFor(item.target),
      score: item.score,
      share: item.share,
      percent: Math.round(Math.min(Math.max(item.share, 0), 1) * 100),
    }));
}
