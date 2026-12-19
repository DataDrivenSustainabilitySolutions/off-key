import { useParams } from "react-router-dom";
import { NewMonitor as NewMonitorPage } from "@/features/conversations/NewMonitor";

/** Each conversation opens afresh, without the draft or errors of the one before. */
export default function NewMonitor() {
  const { conversationId } = useParams();
  return <NewMonitorPage key={conversationId ?? "new"} />;
}
