import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { getErrorMessage } from "@/lib/errors";
import type { ExperimentFront, ExperimentTable, InvestigationEntry, StudyView } from "@/types/dojo.generated";
import { EChart } from "../charts/EChart";
import { useChartColors } from "../charts/use-chart-colors";
import { dojoApi } from "./api";
import { formatSpread, frontChartOption } from "./experiments";

type Cited = { front?: ExperimentFront; table?: ExperimentTable; study?: StudyView };

/** What an evidence entry cites, drawn where it can be: an experiment's front or table, or a link to the study or run. */
export function InvestigationEvidence({ entry }: { entry: InvestigationEntry }) {
  const { resolvedTheme, colors } = useChartColors();
  const [cited, setCited] = useState<Cited>({});
  const [error, setError] = useState("");
  const objectives = entry.objectives ?? [];
  const key = objectives.join(",");
  useEffect(() => {
    if (entry.missing) return;
    const controller = new AbortController();
    const { signal } = controller;
    const read: Promise<Cited> = entry.experiment_id && key
      ? dojoApi.experimentFront(entry.experiment_id, key.split(","), [], signal).then(front => ({ front }))
      : entry.experiment_id && entry.metric
        ? dojoApi.experimentTable(entry.experiment_id, { metric: entry.metric }, signal).then(table => ({ table }))
        : entry.study_id ? dojoApi.study(entry.study_id, signal).then(study => ({ study })) : Promise.resolve({});
    read.then(result => { if (!signal.aborted) { setCited(result); setError(""); } },
      reason => { if (!signal.aborted) setError(getErrorMessage(reason)); });
    return () => controller.abort();
  }, [entry.experiment_id, entry.study_id, entry.metric, entry.missing, key]);
  const option = useMemo(() => cited.front && frontChartOption(cited.front, 0, 1, colors), [cited.front, colors]);
  if (entry.missing) return <p className="dj-help">What this evidence cites was deleted after it was written.</p>;
  const link = entry.experiment_id ? <Link to={`/dojo?experiment=${encodeURIComponent(entry.experiment_id)}`}>Open the experiment</Link>
    : entry.run_id ? <Link to={`/dojo?run=${encodeURIComponent(entry.run_id)}`}>Open the run</Link>
      : cited.study ? <Link to={`/dojo?suite=${encodeURIComponent(cited.study.suite_id)}&study=${encodeURIComponent(cited.study.id)}`}>
        Open the study {cited.study.name}</Link> : null;
  return <div className="dj-evidence">
    {error && <p className="dj-error" role="alert">{error}</p>}
    {cited.front && option && <EChart option={option} resolvedTheme={resolvedTheme} className="dj-chart dj-chart--front"
      accessibleDescription={`The experiment's arms by ${objectives.join(" and ")}; ${cited.front.front.length} on the front`} />}
    {cited.table && <div className="dj-table-scroll"><table className="dj-table dj-front-table" aria-label={`Arms by ${cited.table.metric}`}>
      <thead><tr><th scope="col">Arm</th><th scope="col" className="dj-num">{cited.table.metric} over all suites</th></tr></thead>
      <tbody>{cited.table.overall.map(item => <tr key={item.arm}><th scope="row" className="dj-name">{item.arm}</th>
        <td className="dj-num">{formatSpread(item.value)}</td></tr>)}</tbody>
    </table></div>}
    {link && <p className="dj-help">{link}</p>}
  </div>;
}
