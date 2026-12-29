"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import MarkdownContent from "../../components/MarkdownContent";
import { apiFetch } from "../../lib/auth";
import { useToast } from "../../components/Toasts";
import { useAuth } from "../../context/AuthProvider";
import { submitFeedback } from "../../lib/chat";
import { ALLOWED_EXTENSIONS, fileProblem, indexDocument, openDocument, uploadFile } from "../../lib/documents";
import { useChatShell } from "./ChatShell";
import { EmptyState } from "./EmptyState";
import { TicketCard } from "./TicketCard";
import type { Message, Source } from "./types";
import { useDocuments } from "./useDocuments";

interface StreamEvent {
  type: "conversation" | "run_id" | "status" | "sources" | "not_found" | "ticket" | "token" | "blocked" | "error" | "done";
  conversation_id?: string;
  run_id?: string;
  stage?: string;
  ticket_id?: string;
  sources?: Source[];
  text?: string;
  detail?: string;
}

// What the backend is doing while the user waits for the answer.
const STAGE_LABELS: Record<string, string> = {
  searching: "Searching your documents…",
  ranking: "Picking the most relevant parts…",
  searching_more: "Looking for the missing details…",
  calculating: "Calculating from your spreadsheets…",
  writing: "Writing the answer…",
};

function createId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : Math.random().toString(36).slice(2);
}

/**
 * POSTs the query and yields each server-sent event as it arrives, so the
 * caller can render the answer token-by-token instead of waiting for the
 * whole response. Not built on EventSource (GET-only, no request body/custom
 * headers) — this reads the fetch Response body stream directly and parses
 * the same "data: {...}\n\n" wire format by hand.
 */
async function* streamChatQuery(
  query: string,
  conversationId: string | undefined,
  documentId: string | null,
  signal: AbortSignal,
): AsyncGenerator<StreamEvent> {
  const response = await apiFetch("/chat/query", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, conversation_id: conversationId ?? null, ...(documentId && { document_id: documentId }) }),
    signal,
  });

  if (!response.ok || !response.body) {
    let message = `Request failed (${response.status}).`;
    try {
      const body = await response.json();
      if (body?.detail) message = body.detail;
    } catch {
      // fall back to the default message above
    }
    throw new Error(message);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let boundary: number;
    while ((boundary = buffer.indexOf("\n\n")) !== -1) {
      const rawEvent = buffer.slice(0, boundary).trim();
      buffer = buffer.slice(boundary + 2);
      if (!rawEvent.startsWith("data: ")) continue;
      try {
        yield JSON.parse(rawEvent.slice("data: ".length)) as StreamEvent;
      } catch {
        // Malformed/partial line — skip it rather than crash the stream.
      }
    }
  }
}

interface ChatViewProps {
  conversationId?: string;
  initialMessages?: Message[];
}

export function ChatView({ conversationId, initialMessages }: ChatViewProps) {
  const router = useRouter();
  const { user } = useAuth();
  const { nameOpenChat, notifySaved } = useChatShell();
  const pathname = usePathname();
  // Set by "Ask about this document": questions then search only that document.
  const chosenDocumentId = useSearchParams().get("document");
  const [messages, setMessages] = useState<Message[]>(initialMessages ?? []);
  const [input, setInput] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  // The in-progress assistant reply, updated on every token while streaming.
  // Kept separate from `messages` (rather than mutating an item in that
  // array on every token) and only "promoted" into a real Message once the
  // stream finishes — see handleSend.
  const [streamingMessage, setStreamingMessage] = useState<{ content: string; sources?: Source[] } | null>(null);
  const [stage, setStage] = useState<string | null>(null);
  const isEmpty = messages.length === 0 && !isLoading;
  const documents = useDocuments(isEmpty || chosenDocumentId !== null, chosenDocumentId);
  const chosenDocument = documents.data?.find((d) => d.document_id === chosenDocumentId);
  const isChosenDocumentGone = chosenDocumentId !== null && documents.data !== null && !chosenDocument;
  const searchedDocumentId = isChosenDocumentGone ? null : chosenDocumentId;
  const bottomRef = useRef<HTMLDivElement>(null);
  // False once the user scrolls up, so a streaming answer doesn't pull them back down.
  const followBottom = useRef(true);
  const abortRef = useRef<AbortController | null>(null);
  const isMounted = useRef(true);
  const uploadedFiles = useRef<Map<string, File>>(new Map());
  const fileInputRef = useRef<HTMLInputElement>(null);
  // Tracks the conversation once the first message establishes it — a ref
  // (not state) because handleSend's closure needs the up-to-the-moment
  // value synchronously, before any re-render would land it in state.
  const activeConversationId = useRef(conversationId);

  const isUploadInFlight = useMemo(
    () => messages.some((m) => m.upload && (m.upload.status === "uploading" || m.upload.status === "syncing")),
    [messages],
  );

  useEffect(() => {
    isMounted.current = true;
    return () => {
      isMounted.current = false;
    };
  }, []);

  useEffect(() => {
    if (followBottom.current) bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, isLoading, streamingMessage]);

  const updateUpload = useCallback((id: string, upload: Message["upload"]) => {
    setMessages((prev) => prev.map((m) => (m.id === id ? { ...m, upload } : m)));
  }, []);

  const indexUpload = useCallback(
    (id: string, fileName: string, documentId: string) => {
      updateUpload(id, { fileName, documentId, status: "syncing" });
      indexDocument(documentId)
        .then(() => updateUpload(id, { fileName, documentId, status: "success" }))
        .catch((error: Error) =>
          updateUpload(id, {
            fileName,
            documentId,
            status: "error",
            message: `Uploaded, but it can't be searched yet. ${error.message}`,
            retryStep: "index",
          }),
        );
    },
    [updateUpload],
  );

  const startUpload = useCallback(
    (id: string, file: File) => {
      updateUpload(id, { fileName: file.name, status: "uploading", progress: 0 });
      uploadFile(file, (progress) => updateUpload(id, { fileName: file.name, status: "uploading", progress }))
        .then((response) => {
          const documentId = response.document_id;
          if (response.duplicate) updateUpload(id, { fileName: file.name, documentId, status: "duplicate" });
          else indexUpload(id, file.name, documentId);
        })
        .catch((error: Error) =>
          updateUpload(id, { fileName: file.name, status: "error", message: error.message, retryStep: "upload" }),
        );
    },
    [indexUpload, updateUpload],
  );

  const handleFileSelected = useCallback(
    (file: File) => {
      const id = createId();
      const problem = fileProblem(file);
      followBottom.current = true;
      setMessages((prev) => [
        ...prev,
        {
          id,
          role: "assistant",
          content: "",
          upload: problem
            ? { fileName: file.name, status: "error", message: problem }
            : { fileName: file.name, status: "uploading", progress: 0 },
        },
      ]);
      if (problem) return;
      uploadedFiles.current.set(id, file);
      startUpload(id, file);
    },
    [startUpload],
  );

  const retryUpload = useCallback(
    (message: Message) => {
      const file = uploadedFiles.current.get(message.id);
      if (!file) return;
      const documentId = message.upload?.documentId;
      if (message.upload?.retryStep === "index" && documentId) indexUpload(message.id, file.name, documentId);
      else startUpload(message.id, file);
    },
    [indexUpload, startUpload],
  );

  const handleFileInputChange = useCallback(
    (event: React.ChangeEvent<HTMLInputElement>) => {
      const file = event.target.files?.[0];
      if (file) handleFileSelected(file);
      event.target.value = "";
    },
    [handleFileSelected],
  );

  const ask = useCallback(
    async (query: string) => {
      const controller = new AbortController();
      abortRef.current = controller;
      followBottom.current = true;

      setMessages((prev) => [...prev, { id: createId(), role: "user", content: query }]);
      setIsLoading(true);
      setStreamingMessage(null);
      setStage(null);

      let text = "";
      let sources: Source[] | undefined;
      let runId: string | undefined;
      let newConversationId: string | null = null;
      let notFound = false;
      let ticketId: string | undefined;
      let isDone = false;
      let notice: string | undefined;

      try {
        for await (const event of streamChatQuery(
          query,
          activeConversationId.current,
          searchedDocumentId,
          controller.signal,
        )) {
          if (event.type === "conversation" && event.conversation_id) {
            // Used once the stream has finished; see below.
            newConversationId = event.conversation_id;
          } else if (event.type === "run_id" && event.run_id) {
            runId = event.run_id;
          } else if (event.type === "status" && event.stage) {
            setStage(event.stage);
          } else if (event.type === "sources" && event.sources) {
            // Captured but not shown yet — sources arrive before generation
            // even starts, so surfacing them immediately would show a
            // "Sources" block sitting above an empty bubble for a few
            // seconds. Keep the loading skeleton up until the first token
            // actually lands, then reveal sources and text together.
            sources = event.sources;
          } else if (event.type === "not_found") {
            notFound = true;
          } else if (event.type === "ticket" && event.ticket_id) {
            ticketId = event.ticket_id;
          } else if (event.type === "token" && event.text) {
            text += event.text;
            setStreamingMessage({ content: text, sources });
          } else if (event.type === "blocked") {
            // The text that follows replaces everything shown so far.
            text = "";
            sources = undefined;
          } else if (event.type === "error" && event.detail) {
            notice = event.detail;
          } else if (event.type === "done") {
            isDone = true;
          }
        }
        if (!isDone && !notice) notice = "The connection was lost before the answer was finished.";
      } catch (error) {
        // A dropped connection surfaces here as a TypeError with a browser-specific text.
        notice =
          error instanceof Error && !(error instanceof TypeError)
            ? error.message
            : "The connection was lost before the answer was finished.";
      }
      const isStopped = controller.signal.aborted && !isDone;
      if (isStopped) notice = "Stopped. This answer isn't saved in your chat history.";

      setMessages((prev) => [
        ...prev,
        {
          id: createId(),
          role: "assistant",
          content: text,
          sources: text ? sources : undefined,
          isError: !text && !isStopped,
          notice,
          retryQuery: isDone ? undefined : query,
          notFound,
          ticketId,
          runId,
        },
      ]);
      setStreamingMessage(null);
      setIsLoading(false);
      if (isDone) notifySaved();

      // First message of a new chat — the backend just created the
      // conversation. Move the URL to /chat/{id} so a refresh (or sharing the
      // link) lands back on this same conversation instead of a blank "new
      // chat" page. Skipped if the user has already opened another chat or page.
      if (isDone && newConversationId && !activeConversationId.current && isMounted.current) {
        activeConversationId.current = newConversationId;
        nameOpenChat(newConversationId, searchedDocumentId ? `?document=${searchedDocumentId}` : "");
      }
    },
    [nameOpenChat, notifySaved, searchedDocumentId],
  );

  const handleSend = useCallback(() => {
    const query = input.trim();
    if (!query || isLoading) return;
    setInput("");
    void ask(query);
  }, [input, isLoading, ask]);

  const handleRetry = useCallback(
    (message: Message) => {
      if (!message.retryQuery) return;
      // Replaces the failed attempt: both the question and the reply under it.
      setMessages((prev) => {
        const index = prev.findIndex((m) => m.id === message.id);
        let question = index - 1;
        while (question >= 0 && prev[question].role !== "user") question--;
        return prev.filter((_, i) => i !== index && i !== question);
      });
      void ask(message.retryQuery);
    },
    [ask],
  );

  const handleKeyDown = useCallback(
    (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        handleSend();
      }
    },
    [handleSend],
  );

  const handleFeedback = useCallback((messageId: string, runId: string, isPositive: boolean) => {
    // Optimistic: lock in the choice immediately, revert only if the
    // request actually fails — same pattern as the suspend/unsuspend
    // toggle on the admin dashboard.
    setMessages((prev) =>
      prev.map((m) => (m.id === messageId ? { ...m, feedback: isPositive ? "up" : "down" } : m)),
    );
    submitFeedback(runId, isPositive).catch(() => {
      setMessages((prev) => prev.map((m) => (m.id === messageId ? { ...m, feedback: undefined } : m)));
    });
  }, []);

  const chooseDocument = (documentId: string | null) =>
    router.replace(documentId ? `${pathname}?document=${encodeURIComponent(documentId)}` : pathname);

  return (
    <main className="flex min-h-0 flex-1 flex-col">
      <div
        className="min-h-0 flex-1 overflow-y-auto px-4 py-6"
        onScroll={(event) => {
          const { scrollHeight, scrollTop, clientHeight } = event.currentTarget;
          followBottom.current = scrollHeight - scrollTop - clientHeight < 80;
        }}
      >
        {isEmpty ? (
          <div className="flex min-h-full items-center justify-center">
            <EmptyState
              isAdmin={user?.is_admin ?? false}
              isDemo={user?.is_demo ?? false}
              documents={documents}
              chosenDocument={chosenDocument}
              onAsk={(question) => void ask(question)}
              onUpload={() => fileInputRef.current?.click()}
            />
          </div>
        ) : (
          <div className="mx-auto flex max-w-2xl flex-col gap-5">
            {messages.map((message) => (
              <ChatBubble
                key={message.id}
                message={message}
                onFeedback={handleFeedback}
                onRetry={isLoading ? undefined : handleRetry}
                onRetryUpload={isUploadInFlight ? undefined : retryUpload}
                onUpload={user?.is_admin && !isUploadInFlight ? () => fileInputRef.current?.click() : undefined}
                onAskAbout={chooseDocument}
                isAdmin={user?.is_admin ?? false}
              />
            ))}

            {isLoading && streamingMessage === null && <LoadingBubble label={stage ? STAGE_LABELS[stage] : undefined} />}
            {isLoading && streamingMessage !== null && (
              <ChatBubble
                message={{
                  id: "streaming",
                  role: "assistant",
                  content: streamingMessage.content,
                  sources: streamingMessage.sources,
                }}
              />
            )}

            <div ref={bottomRef} />
          </div>
        )}
      </div>

      <div className="border-t border-gray-200 bg-white px-4 py-4">
        {chosenDocumentId && (
          <div className="mx-auto mb-2 flex max-w-2xl items-center gap-2 text-xs text-gray-600">
            <p role="status" className="min-w-0 truncate">
              {isChosenDocumentGone ? (
                "That document isn't available any more, so all your documents are searched."
              ) : (
                <>
                  Searching only{" "}
                  <span className="font-medium text-gray-900">{chosenDocument?.filename ?? "the chosen document"}</span>
                  {chosenDocument?.status === "processing" && " (still processing)"}
                </>
              )}
            </p>
            <button
              type="button"
              onClick={() => chooseDocument(null)}
              className="shrink-0 rounded px-1.5 py-0.5 font-medium text-blue-600 hover:bg-blue-50"
            >
              {isChosenDocumentGone ? "OK" : "Search all documents"}
            </button>
          </div>
        )}
        <div className="mx-auto flex max-w-2xl items-end gap-2">
          {user?.is_admin && (
            <>
              <input
                ref={fileInputRef}
                type="file"
                accept={ALLOWED_EXTENSIONS.join(",")}
                className="hidden"
                onChange={handleFileInputChange}
                disabled={isUploadInFlight}
              />
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={isUploadInFlight}
                title="Attach a document (.pdf, .docx, .xlsx, .csv)"
                aria-label="Attach a document"
                className="flex h-[42px] w-[42px] shrink-0 items-center justify-center rounded-lg border border-gray-300 text-gray-500 shadow-sm transition-colors hover:bg-gray-50 hover:text-gray-700 disabled:cursor-not-allowed disabled:bg-gray-50 disabled:text-gray-300"
              >
                <svg aria-hidden="true" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" strokeWidth={1.5} stroke="currentColor" className="h-5 w-5">
                  <path strokeLinecap="round" strokeLinejoin="round" d="M18.375 12.739l-7.693 7.693a4.5 4.5 0 0 1-6.364-6.364l10.94-10.94A3 3 0 1 1 19.5 7.372L8.552 18.32m.009-.01-.01.01m5.699-9.941-7.81 7.81a1.5 1.5 0 0 0 2.112 2.13" />
                </svg>
              </button>
            </>
          )}
          <textarea
            value={input}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={handleKeyDown}
            aria-label="Your question"
            placeholder="Ask a question..."
            rows={1}
            className="flex-1 resize-none rounded-lg border border-gray-300 px-3.5 py-2.5 text-sm text-gray-900 shadow-sm placeholder:text-gray-500 focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500 disabled:bg-gray-50 disabled:text-gray-400"
          />
          {isLoading ? (
            <button
              type="button"
              onClick={() => abortRef.current?.abort()}
              aria-label="Stop answering"
              title="Stop answering"
              className="flex h-[42px] w-[42px] shrink-0 items-center justify-center rounded-lg bg-slate-800 text-white shadow-sm transition-colors hover:bg-slate-700"
            >
              <span aria-hidden="true" className="h-3.5 w-3.5 rounded-sm bg-white" />
            </button>
          ) : (
            <button
              type="button"
              onClick={handleSend}
              disabled={!input.trim()}
              aria-label="Send message"
              className="flex h-[42px] w-[42px] shrink-0 items-center justify-center rounded-lg bg-gradient-to-br from-blue-600 to-indigo-600 text-white shadow-sm transition-all hover:shadow-md disabled:cursor-not-allowed disabled:from-gray-300 disabled:to-gray-300 disabled:shadow-none"
            >
              <svg aria-hidden="true" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" strokeWidth={2} stroke="currentColor" className="h-5 w-5">
                <path strokeLinecap="round" strokeLinejoin="round" d="M4.5 10.5 12 3m0 0 7.5 7.5M12 3v18" />
              </svg>
            </button>
          )}
        </div>
      </div>
    </main>
  );
}

function Avatar({ role, isError }: { role: Message["role"]; isError?: boolean }) {
  if (role === "user") {
    return (
      <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-blue-500 to-indigo-600 text-xs font-semibold text-white shadow-sm">
        U
      </div>
    );
  }
  return (
    <div
      className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-xs font-semibold shadow-sm ${
        isError ? "bg-red-100 text-red-600" : "bg-gradient-to-br from-slate-700 to-slate-900 text-white"
      }`}
    >
      {isError ? "!" : "AI"}
    </div>
  );
}

const SMALL_BUTTON =
  "mt-2 rounded-md border border-gray-300 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 shadow-sm transition-colors hover:bg-gray-50";

function UploadCard({
  upload,
  onRetry,
  onAskAbout,
}: {
  upload: NonNullable<Message["upload"]>;
  onRetry?: () => void;
  onAskAbout?: (documentId: string) => void;
}) {
  const { documentId } = upload;
  return (
    <div className="flex items-start gap-3">
      <Avatar role="assistant" isError={upload.status === "error"} />
      <div className="max-w-[75%] rounded-2xl border border-gray-200 bg-white px-4 py-3 text-sm shadow-sm">
        <p className="truncate font-medium text-gray-700">{upload.fileName}</p>

        {upload.status === "uploading" && (
          <div className="mt-2">
            <div className="h-1.5 w-48 overflow-hidden rounded-full bg-gray-200">
              <div
                className="h-full rounded-full bg-blue-600 transition-all duration-150"
                style={{ width: `${upload.progress ?? 0}%` }}
              />
            </div>
            <p className="mt-1 text-xs text-gray-500">Uploading… {upload.progress ?? 0}%</p>
          </div>
        )}

        {upload.status === "syncing" && (
          <div className="mt-2 flex items-center gap-2">
            <div className="h-4 w-4 shrink-0 animate-spin rounded-full border-2 border-blue-300 border-t-blue-600" />
            <p className="text-xs text-blue-600">Processing… this can take a minute or two.</p>
          </div>
        )}

        {upload.status === "success" && (
          <p className="mt-1 text-xs text-green-600">Ready. You can now ask questions about this document.</p>
        )}

        {upload.status === "duplicate" && (
          <p className="mt-1 text-xs text-gray-500">This exact file was uploaded before, so it wasn&apos;t added again.</p>
        )}

        {(upload.status === "success" || upload.status === "duplicate") && documentId && onAskAbout && (
          <button type="button" onClick={() => onAskAbout(documentId)} className={SMALL_BUTTON}>
            Ask about this document
          </button>
        )}

        {upload.status === "error" && (
          <>
            <p className="mt-1 text-xs text-red-600">{upload.message ?? "Something went wrong."}</p>
            {upload.retryStep && onRetry && (
              <button type="button" onClick={onRetry} className={SMALL_BUTTON}>
                {upload.retryStep === "index" ? "Try processing again" : "Retry upload"}
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}

function ChatBubble({
  message,
  onFeedback,
  onRetry,
  onRetryUpload,
  onUpload,
  onAskAbout,
  isAdmin,
}: {
  message: Message;
  onFeedback?: (messageId: string, runId: string, isPositive: boolean) => void;
  onRetry?: (message: Message) => void;
  onRetryUpload?: (message: Message) => void;
  onUpload?: () => void;
  onAskAbout?: (documentId: string) => void;
  isAdmin?: boolean;
}) {
  const showToast = useToast();
  if (message.upload) {
    return (
      <UploadCard
        upload={message.upload}
        onRetry={onRetryUpload && (() => onRetryUpload(message))}
        onAskAbout={onAskAbout}
      />
    );
  }

  const isUser = message.role === "user";
  const openAction = (source: Source | undefined) => {
    const documentId = source?.document_id;
    if (!documentId) return undefined;
    return {
      label: `Open ${source.doc_name}`,
      onClick: () => void openDocument(documentId, source.excerpt).catch((error: Error) => showToast(error.message, "error")),
    };
  };
  // No feedback on error bubbles (nothing real to rate) or before the
  // stream has finished (message.runId is only set on the final, promoted
  // message — see handleSend — never on the in-progress streaming bubble).
  const showFeedback = !isUser && !message.isError && !message.retryQuery && message.runId && onFeedback;

  return (
    <div className={`flex items-start gap-3 ${isUser ? "flex-row-reverse" : ""}`}>
      <Avatar role={message.role} isError={message.isError} />
      <div
        className={`max-w-[75%] rounded-2xl px-4 py-2.5 text-sm leading-relaxed shadow-sm ${
          isUser
            ? "bg-gradient-to-br from-blue-600 to-indigo-600 text-white"
            : message.isError
              ? "border border-red-200 bg-red-50 text-red-700"
              : "border border-gray-200 bg-white text-gray-900"
        }`}
      >
        {isUser ? (
          <p className="whitespace-pre-wrap">{message.content}</p>
        ) : (
          message.content && <MarkdownContent content={message.content} citationAction={(number) => openAction(message.sources?.[number - 1])} />
        )}

        {message.ticketId && <TicketCard ticketId={message.ticketId} />}

        {message.notFound && (
          <div className="mt-1 text-gray-500">
            {isAdmin
              ? "Try different words, or upload a document that covers it."
              : "Try different words, or ask your admin to share a document that covers it."}
            {onUpload && (
              <div>
                <button type="button" onClick={onUpload} className={SMALL_BUTTON}>
                  Upload a document
                </button>
              </div>
            )}
          </div>
        )}

        {message.notice && (
          <p role="status" className={message.content ? "mt-2 border-t border-gray-100 pt-2 text-xs text-gray-500" : ""}>
            {message.notice}
          </p>
        )}
        {message.retryQuery && onRetry && (
          <button type="button" onClick={() => onRetry(message)} className={SMALL_BUTTON}>
            Retry
          </button>
        )}

        {message.sources && message.sources.length > 0 && (
          <details className="mt-2 text-xs">
            <summary className="cursor-pointer select-none font-medium text-gray-500 hover:text-gray-700">
              Sources ({message.sources.length})
            </summary>
            <ul className="mt-2 space-y-2">
              {message.sources.map((source, index) => {
                const open = openAction(source);
                return (
                  <li key={`${source.chunk_id}-${index}`} className="rounded-md border border-gray-200 bg-gray-50 p-2">
                    <p className="font-medium text-gray-700 [overflow-wrap:anywhere]">
                      [{index + 1}]{" "}
                      {open ? (
                        <button type="button" onClick={open.onClick} title={open.label} className="text-left text-blue-700 hover:underline">
                          {source.doc_name}
                        </button>
                      ) : (
                        source.doc_name
                      )}
                    </p>
                    <p className="mt-1 text-gray-500">{source.excerpt}</p>
                    {source.sql && (
                      <details className="mt-1">
                        <summary className="cursor-pointer select-none text-gray-600 hover:text-gray-800">
                          How this was calculated
                        </summary>
                        <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap rounded bg-slate-900 p-2 font-mono text-[11px] text-slate-100 [overflow-wrap:anywhere]">
                          {source.sql}
                        </pre>
                      </details>
                    )}
                  </li>
                );
              })}
            </ul>
          </details>
        )}

        {showFeedback && (
          <div className="mt-2 flex items-center gap-1 border-t border-gray-100 pt-2">
            <button
              onClick={() => onFeedback(message.id, message.runId!, true)}
              aria-label="Good answer"
              title="Good answer"
              className={`rounded-md px-1.5 py-0.5 text-sm transition-opacity ${
                message.feedback === "up" ? "opacity-100" : "opacity-40 hover:opacity-70"
              }`}
            >
              👍
            </button>
            <button
              onClick={() => onFeedback(message.id, message.runId!, false)}
              aria-label="Bad answer"
              title="Bad answer"
              className={`rounded-md px-1.5 py-0.5 text-sm transition-opacity ${
                message.feedback === "down" ? "opacity-100" : "opacity-40 hover:opacity-70"
              }`}
            >
              👎
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

function LoadingBubble({ label }: { label?: string }) {
  return (
    <div className="flex items-start gap-3">
      <Avatar role="assistant" />
      <div className="max-w-[75%] space-y-2 rounded-2xl border border-gray-200 bg-white px-4 py-3 shadow-sm">
        <p role="status" className="text-xs text-gray-500">
          {label ?? "Working on it…"}
        </p>
        <div className="h-2.5 w-40 animate-pulse rounded bg-gray-200" />
        <div className="h-2.5 w-56 animate-pulse rounded bg-gray-200" />
        <div className="h-2.5 w-32 animate-pulse rounded bg-gray-200" />
      </div>
    </div>
  );
}
