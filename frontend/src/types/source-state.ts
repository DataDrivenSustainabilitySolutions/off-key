/**
 * The one state a source circle shows. Colour says whether it needs you: `live`
 * (listening, all well), `anomaly` (a monitor raised one in the last 24 hours),
 * `problem` (a watching monitor gets no data, or the broker connection fails)
 * and `off` (nothing listens). Fill says whether values are arriving.
 */
export type SourceTone = "live" | "anomaly" | "problem" | "off";
export type SourceState = { tone: SourceTone; filled: boolean; label: string };
