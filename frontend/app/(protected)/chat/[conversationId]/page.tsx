"use client";

import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { ChatSkeleton } from "../../../components/ChatSkeleton";
import { ErrorState } from "../../../components/ErrorState";
import { getConversation } from "../../../lib/conversations";
import { ChatView } from "../ChatView";
import type { Message } from "../types";

function createId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : Math.random().toString(36).slice(2);
}

export default function ConversationPage() {
  const params = useParams<{ conversationId: string }>();
  const conversationId = params.conversationId;
  const [messages, setMessages] = useState<Message[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);

  useEffect(() => {
    let cancelled = false;
    setMessages(null);
    setError(null);

    getConversation(conversationId)
      .then((conversation) => {
        if (cancelled) return;
        setMessages(
          conversation.messages.map((message) => ({
            id: createId(),
            role: message.role,
            content: message.content,
            sources: message.sources.length > 0 ? message.sources : undefined,
            runId: message.run_id,
            notFound: message.not_found,
            ticketId: message.ticket_id ?? undefined,
          })),
        );
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      });

    return () => {
      cancelled = true;
    };
  }, [conversationId, attempt]);

  if (error) {
    return (
      <main className="flex min-h-0 flex-1 items-center justify-center px-6">
        <div className="w-full max-w-md">
          <ErrorState title="Couldn't open this chat" message={error} onRetry={retry} />
        </div>
      </main>
    );
  }

  if (messages === null) {
    return (
      <main className="min-h-0 flex-1 overflow-hidden">
        <ChatSkeleton />
      </main>
    );
  }

  // key forces a full remount when switching between conversations (e.g.
  // clicking a different sidebar row) — without it, ChatView's internal
  // activeConversationId ref would keep pointing at the previous id.
  return <ChatView key={conversationId} conversationId={conversationId} initialMessages={messages} />;
}
