"use client";

import { useState, type FormEvent } from "react";
import { ErrorState } from "../../components/ErrorState";
import MarkdownContent from "../../components/MarkdownContent";
import { runCopilot, type CopilotAction, type CopilotMessage, type CopilotToolCall } from "../../lib/admin";
import { INPUT, PRIMARY_BUTTON, Section } from "./ui";

interface DisplayMessage extends CopilotMessage {
  toolCalls?: CopilotToolCall[];
  actionsTaken?: CopilotAction[];
}

// The API returns the names of its internal tools.
const TOOL_LABELS: Record<string, string> = {
  get_org_stats: "usage",
  get_recent_errors: "recent errors",
  get_knowledge_gaps: "unanswered questions",
  get_user_breakdown: "usage by member",
  get_audit_log: "activity log",
  retry_failed_query: "a failed question",
  notify_admin: "email",
};

export function Copilot() {
  const [messages, setMessages] = useState<DisplayMessage[]>([]);
  const [input, setInput] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // `conversation` ends with the question to answer.
  const send = async (conversation: DisplayMessage[]) => {
    setMessages(conversation);
    setError(null);
    setIsLoading(true);
    const history = conversation.slice(0, -1).map(({ role, content }) => ({ role, content }));
    try {
      const result = await runCopilot(conversation[conversation.length - 1].content, history);
      setMessages([
        ...conversation,
        { role: "assistant", content: result.answer, toolCalls: result.tool_calls, actionsTaken: result.actions_taken },
      ]);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setIsLoading(false);
    }
  };

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    const question = input.trim();
    if (!question || isLoading) return;
    setInput("");
    // A question that failed was never answered, so don't send it as history.
    const answered = messages[messages.length - 1]?.role === "user" ? messages.slice(0, -1) : messages;
    void send([...answered, { role: "user", content: question }]);
  };

  return (
    <Section
      title="Ask about this workspace"
      description="Asks an AI assistant about errors, unanswered questions or usage. It can also retry a failed question and email you. The conversation isn't saved."
    >
      <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
        {messages.length > 0 && (
          <div aria-live="polite" className="mb-3 max-h-96 space-y-3 overflow-y-auto rounded-md bg-gray-50 p-3 text-sm">
            {messages.map((message, index) =>
              message.role === "user" ? (
                <p key={index} className="ml-auto w-fit max-w-[85%] whitespace-pre-wrap rounded-lg bg-blue-600 px-3 py-2 text-white">
                  {message.content}
                </p>
              ) : (
                <div key={index} className="max-w-[85%]">
                  <div className="rounded-lg border border-gray-200 bg-white px-3 py-2 text-gray-900">
                    <MarkdownContent content={message.content} />
                  </div>
                  {message.toolCalls && message.toolCalls.length > 0 && (
                    <p className="mt-1 text-xs text-gray-600">
                      Checked: {Array.from(new Set(message.toolCalls.map((t) => TOOL_LABELS[t.tool_name] ?? "other data"))).join(", ")}
                    </p>
                  )}
                  {message.actionsTaken?.map((action, i) => (
                    <p key={i} className="mt-1 text-xs font-medium text-amber-800">
                      {action.action_type === "email" ? "Sent an email" : "Retried a question"}: {action.summary}
                    </p>
                  ))}
                </div>
              ),
            )}
            {isLoading && <p className="text-xs text-gray-600">Looking into it…</p>}
          </div>
        )}

        {error && (
          <div className="mb-3">
            <ErrorState title="Couldn't get an answer" message={error} onRetry={() => void send(messages)} />
          </div>
        )}

        <form onSubmit={handleSubmit} className="flex items-center gap-2">
          <input
            type="text"
            aria-label="Question about this workspace"
            placeholder="Why did errors go up this week?"
            value={input}
            onChange={(event) => setInput(event.target.value)}
            className={INPUT}
          />
          <button type="submit" disabled={isLoading || !input.trim()} className={PRIMARY_BUTTON}>
            Ask
          </button>
        </form>
      </div>
    </Section>
  );
}
