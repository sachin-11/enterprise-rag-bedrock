import { ErrorState } from "../../components/ErrorState";
import type { DocumentSummary } from "../../lib/documents";
import type { DocumentsState } from "./useDocuments";

interface EmptyStateProps {
  isAdmin: boolean;
  isDemo: boolean;
  documents: DocumentsState;
  /** The only document being searched, if the user picked one. */
  chosenDocument?: DocumentSummary;
  onAsk: (question: string) => void;
  onUpload: () => void;
}

interface SuggestedQuestion {
  text: string;
  /** What the question shows about the app. */
  note?: string;
}

/** Their answers depend on the documents from backend/scripts/seed_demo.py. */
const DEMO_QUESTIONS: SuggestedQuestion[] = [
  { text: "How many PTO days do I get, and can I carry them over?", note: "Answer with its source" },
  { text: "What is the hotel limit on a business trip, and do I need a receipt?", note: "Needs two documents" },
  { text: "Who had the most sales in March 2026, and how much?", note: "Calculated from a spreadsheet" },
  { text: "VPN error NR-4012 aa raha hai, kya karu?", note: "Asked in Hinglish" },
  { text: "What is the salary band for a Senior Robotics Engineer?", note: "In a document you can't access" },
  { text: "Does the company pay for gym memberships?", note: "Not in the documents" },
];

const isSpreadsheet = (document: DocumentSummary) => /\.(xlsx|csv)$/i.test(document.filename);

/**
 * Up to four questions about the newest documents. They name the document
 * because a general question ("what do my documents cover?") finds only weakly
 * related passages.
 */
function suggestQuestions(documents: DocumentSummary[], chosenDocument?: DocumentSummary): string[] {
  if (chosenDocument && isSpreadsheet(chosenDocument)) {
    return [
      "How many rows are there, and what does each column hold?",
      "What are the totals of the number columns?",
      "Which are the five highest values?",
      "How does it break down by category?",
    ];
  }
  if (chosenDocument) {
    return [
      "What is this document about?",
      "What are the key points?",
      "Which dates and numbers does it mention?",
      "Which people or organizations does it mention?",
    ];
  }
  const hasOnlySpreadsheets = documents.every(isSpreadsheet);
  const names = [...documents]
    .filter((document) => hasOnlySpreadsheets || !isSpreadsheet(document))
    .filter((document) => document.status !== "processing" && document.status !== "failed")
    .sort((a, b) => Date.parse(b.upload_timestamp) - Date.parse(a.upload_timestamp))
    .map((document) => document.filename)
    .filter((name, index, all) => all.indexOf(name) === index);
  if (names.length === 0) return [];
  const [newest, ...others] = names;
  if (hasOnlySpreadsheets) {
    return names.slice(0, 4).map((name) => `What are the totals of the number columns in "${name}"?`);
  }
  return [
    `What is "${newest}" about?`,
    `What are the key points in "${newest}"?`,
    ...others.slice(0, 2).map((name) => `What is "${name}" about?`),
    `Which dates and numbers does "${newest}" mention?`,
  ].slice(0, 4);
}

export function EmptyState({ isAdmin, isDemo, documents, chosenDocument, onAsk, onUpload }: EmptyStateProps) {
  const { data, error, retry } = documents;
  const hasNoDocuments = data !== null && data.length === 0;
  let questions: SuggestedQuestion[] = [];
  if (data && isDemo && !chosenDocument && !hasNoDocuments) questions = DEMO_QUESTIONS;
  else if (data) questions = suggestQuestions(data, chosenDocument).map((text) => ({ text }));

  let text = "Every answer shows the sources it came from.";
  if (hasNoDocuments) {
    text = isAdmin
      ? "Upload a PDF, Word, Excel or CSV file to start asking questions."
      : "No documents have been shared with you yet. Ask your admin to share one.";
  } else if (data !== null && questions.length === 0) {
    text = data.some((document) => document.status === "processing")
      ? "Your documents are still being processed. Try again in a minute or two."
      : "Your documents couldn't be processed. See the Documents page for details.";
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

      {data === null && !error && (
        <div role="status" aria-label="Loading suggestions" className="mt-6 grid w-full gap-2 sm:grid-cols-2">
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="h-16 animate-pulse rounded-lg bg-gray-200/70" />
          ))}
        </div>
      )}

      {questions.length > 0 && (
        <ul aria-label="Suggested questions" className="mt-6 grid w-full gap-2 sm:grid-cols-2">
          {questions.map(({ text: question, note }) => (
            <li key={question}>
              <button
                type="button"
                onClick={() => onAsk(question)}
                className="h-full w-full rounded-lg border border-gray-200 bg-white px-4 py-3 text-left text-sm text-gray-700 shadow-sm transition-colors [overflow-wrap:anywhere] hover:border-blue-300 hover:bg-blue-50"
              >
                {question}
                {note && <span className="mt-1 block text-xs text-gray-500">{note}</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
