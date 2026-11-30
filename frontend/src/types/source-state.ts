/**
 * The one state a source circle shows. Colour says whether it needs you: `live`
 * (listening, all well), `anomaly` (a monitor raised one in the last 24 hours),
 * `problem` (a watching monitor gets no data, or the broker connection fails)
 * and `off` (nothing listens). Fill says whether values are arriving.
 */
type SourceTone = "live" | "anomaly" | "problem" | "off";
/**
 * `summary` is the state in a word or two, as a page says it beside a name; `label` explains it.
 * `monitors` counts the running monitors that watch a reading; the circle rings when there is one.
 */
export type SourceState = { tone: SourceTone; filled: boolean; summary: string; label: string; monitors?: number };
