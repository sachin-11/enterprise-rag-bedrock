"use client";

import { useCallback, useEffect, useState } from "react";
import { ErrorState } from "../../components/ErrorState";
import { listDocuments, type DocumentSummary } from "../../lib/documents";

interface EmptyStateProps {
  isAdmin: boolean;
  onAsk: (question: string) => void;
  onUpload: () => void;
}

/**
 * Up to four questions about the newest documents. They name the document
 * because a general question ("what do my documents cover?") finds only weakly
 * related passages.
 */
function suggestQuestions(documents: DocumentSummary[]): string[] {
  const names = [...documents]
    .sort((a, b) => Date.parse(b.upload_timestamp) - Date.parse(a.upload_timestamp))
    .map((document) => document.filename)
    .filter((name, index, all) => all.indexOf(name) === index);
  const [newest, ...others] = names;
  return [
    `What is "${newest}" about?`,
    `What are the key points in "${newest}"?`,
    ...others.slice(0, 2).map((name) => `What is "${name}" about?`),
    `Which dates and numbers does "${newest}" mention?`,
  ].slice(0, 4);
}

export function EmptyState({ isAdmin, onAsk, onUpload }: EmptyStateProps) {
  const [documents, setDocuments] = useState<DocumentSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    listDocuments()
      .then((data) => {
        if (!cancelled) setDocuments(data);
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [attempt]);

  const hasNoDocuments = documents !== null && documents.length === 0;

  let text = "Every answer shows the sources it came from.";
  if (hasNoDocuments) {
    text = isAdmin
      ? "Upload a PDF or Word file to start asking questions."
      : "No documents have been shared with you yet. Ask your admin to share one.";
  }

  return (
    <div className="flex w-full max-w-xl flex-col items-center text-center">
      <div className="mb-5 flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-blue-500 to-indigo-600 text-lg font-semibold text-white shadow-lg shadow-blue-500/20">
        AI
      </div>
      <h1 className="text-xl font-semibold text-gray-900">
        {hasNoDocuments ? "No documents yet" : "Ask about your documents"}
      </h1>
      <p className="mt-2 max-w-sm text-sm leading-relaxed text-gray-600">{text}</p>

      {hasNoDocuments && isAdmin && (
        <button
          type="button"
          onClick={onUpload}
          className="mt-5 rounded-lg bg-blue-600 px-5 py-2.5 text-sm font-medium text-white shadow-sm transition-colors hover:bg-blue-700"
        >
          Upload a document
        </button>
      )}

      {error && (
        <div className="mt-6 w-full max-w-md text-left">
          <ErrorState title="Couldn't load your documents" message={error} onRetry={retry} />
        </div>
      )}

      {documents === null && !error && (
        <div role="status" aria-label="Loading suggestions" className="mt-6 grid w-full gap-2 sm:grid-cols-2">
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="h-16 animate-pulse rounded-lg bg-gray-200/70" />
          ))}
        </div>
      )}

      {documents !== null && documents.length > 0 && (
        <ul aria-label="Suggested questions" className="mt-6 grid w-full gap-2 sm:grid-cols-2">
          {suggestQuestions(documents).map((question) => (
            <li key={question}>
              <button
                type="button"
                onClick={() => onAsk(question)}
                className="h-full w-full rounded-lg border border-gray-200 bg-white px-4 py-3 text-left text-sm text-gray-700 shadow-sm transition-colors [overflow-wrap:anywhere] hover:border-blue-300 hover:bg-blue-50"
              >
                {question}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
