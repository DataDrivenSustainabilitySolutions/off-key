import { SourcesWorkspace } from "@/features/catalogue/SourcesWorkspace";
import { CopyToDojo } from "@/features/dojo/CopyToDojo";
import { SourceMonitoringPanel } from "@/features/monitoring/SourceMonitoringPanel";
import { SourceAnomaliesPanel } from "@/features/reporting/SourceAnomaliesPanel";

/** The Sources workspace and the canonical page for every selected catalogue entity. */
export default function SystemCatalogue() {
  return <SourcesWorkspace
    sourceActions={(scope, readings) => <CopyToDojo compact scope={scope} readings={readings} />}
    monitoringPanel={({ streamIds }) => <SourceMonitoringPanel streamIds={streamIds} />}
    anomaliesPanel={({ node, streamIds }) => <SourceAnomaliesPanel node={node} streamIds={streamIds} />} />;
}
