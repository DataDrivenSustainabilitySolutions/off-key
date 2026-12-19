import { useParams } from "react-router-dom";
import { Chat as ChatPage } from "@/features/conversations/Chat";

/** Each conversation opens afresh, without the draft or errors of the one before. */
export default function Chat() {
  const { conversationId } = useParams();
  return <ChatPage key={conversationId ?? "new"} />;
}
