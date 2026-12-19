import { useId } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { Bot, KeyRound, Terminal, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { AssistantStatus, ConversationAgent } from "@/types/api.generated";
import { MCP_ADDRESS, type Choice } from "./model";

/** The ways an agent can answer: the server's assistant, a key of the member's own agent, or not a subscription. */
export function ConnectAgent({ open, assistant, agents, chosen, onChoose, onClose }: {
  open: boolean;
  assistant?: AssistantStatus;
  agents?: ConversationAgent[];
  chosen?: Choice;
  onChoose: (choice: Choice) => void;
  onClose: () => void;
}) {
  const name = useId();
  const pick = (choice: Choice) => { onChoose(choice); onClose(); };
  return <Dialog.Root open={open} onOpenChange={next => { if (!next) onClose(); }}>
    <Dialog.Portal><Dialog.Overlay className="ex-dialog-overlay" />
      <Dialog.Content className="ex-dialog chat-connect">
        <header><Dialog.Title>Choose who answers</Dialog.Title>
          <Dialog.Close className="ex-icon-button" aria-label="Close"><X size={18} aria-hidden="true" /></Dialog.Close></header>
        <Dialog.Description className="ex-form-dialog-description">
          The agent reads your sources, readings and alarms. When you want a monitor, it designs and tests one and proposes it; you start it.
        </Dialog.Description>

        <h3 className="chat-connect-group">On the server</h3>
        <button type="button" className="chat-option" disabled={!assistant?.available}
          aria-pressed={chosen?.responder === "assistant"} onClick={() => pick({ responder: "assistant" })}>
          <Bot size={18} aria-hidden="true" />
          <span><strong>Assistant</strong>
            <small>{assistant?.available
              ? `Runs here with your operator's Anthropic API key${assistant.model ? ` (${assistant.model})` : ""}.`
              : assistant?.reason ?? "Checking whether the server can run it…"}</small></span>
        </button>

        <h3 className="chat-connect-group">Your own agent</h3>
        {agents?.length ? <div className="chat-options" role="group" aria-labelledby={name}>
          <span id={name} className="ex-sr-only">Agent keys</span>
          {agents.map(agent => <button key={agent.id} type="button" className="chat-option"
            aria-pressed={chosen?.responder === "agent" && chosen.agentId === agent.id}
            onClick={() => pick({ responder: "agent", agentId: agent.id })}>
            <Terminal size={18} aria-hidden="true" />
            <span><strong>{agent.name}</strong><small>Answers over MCP with its key, from wherever it runs.</small></span>
          </button>)}
        </div> : <p className="chat-connect-note">No agent has a key yet. A member who manages members creates one under
          Settings → Account → Agents.</p>}
        <p className="chat-connect-note">Claude Code, Codex or another MCP client connects to <code>{MCP_ADDRESS}</code> with
          the key as its bearer token. Ask it to answer your conversations in Aberration.</p>

        <h3 className="chat-connect-group">Sign in with a subscription</h3>
        <div className="chat-options chat-options-row">
          <button type="button" className="chat-option" disabled>
            <KeyRound size={18} aria-hidden="true" /><span><strong>Sign in with Claude</strong><small>Not available</small></span>
          </button>
          <button type="button" className="chat-option" disabled>
            <KeyRound size={18} aria-hidden="true" /><span><strong>Log in with ChatGPT</strong><small>Not available</small></span>
          </button>
        </div>
        <p className="chat-connect-note">Neither lets another app use your plan for its own calls. To use your plan, run Claude
          Code or Codex on your computer and connect it as your own agent.</p>

        <div className="ex-dialog-actions"><Button type="button" variant="outline" onClick={onClose}>Close</Button></div>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
