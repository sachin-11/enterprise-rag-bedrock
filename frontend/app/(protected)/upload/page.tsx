"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ErrorState } from "../../components/ErrorState";
import { useAuth } from "../../context/AuthProvider";
import { ALLOWED_EXTENSIONS, fileProblem, indexDocument, uploadFile } from "../../lib/documents";

type UploadState =
  | { status: "idle" }
  | { status: "rejected"; file: File; message: string }
  | { status: "uploading"; file: File; progress: number }
  | { status: "upload_failed"; file: File; message: string }
  | { status: "processing" | "ready" | "duplicate"; file: File; documentId: string }
  | { status: "processing_failed"; file: File; documentId: string; message: string };

const PRIMARY_BUTTON =
  "rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white shadow-sm transition-colors hover:bg-blue-700";
const SECONDARY_BUTTON =
  "rounded-md border border-gray-300 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition-colors hover:bg-gray-50";

export default function UploadPage() {
  const { user } = useAuth();
  const router = useRouter();
  const [state, setState] = useState<UploadState>({ status: "idle" });
  const [isDragging, setIsDragging] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (user && !user.is_admin) router.replace("/chat");
  }, [user, router]);

  const process = useCallback(async (file: File, documentId: string) => {
    setState({ status: "processing", file, documentId });
    try {
      await indexDocument(documentId);
      setState({ status: "ready", file, documentId });
    } catch (error) {
      setState({ status: "processing_failed", file, documentId, message: (error as Error).message });
    }
  }, []);

  const upload = useCallback(
    async (file: File) => {
      const problem = fileProblem(file);
      if (problem) {
        setState({ status: "rejected", file, message: problem });
        return;
      }
      setState({ status: "uploading", file, progress: 0 });
      try {
        const response = await uploadFile(file, (progress) =>
          setState((prev) => (prev.status === "uploading" ? { ...prev, progress } : prev)),
        );
        if (response.duplicate) setState({ status: "duplicate", file, documentId: response.document_id });
        else await process(file, response.document_id);
      } catch (error) {
        setState({ status: "upload_failed", file, message: (error as Error).message });
      }
    },
    [process],
  );

  const reset = () => setState({ status: "idle" });

  if (!user?.is_admin) return null;

  return (
    <main className="flex min-h-0 flex-1 flex-col items-center overflow-y-auto px-4 py-10 sm:px-6">
      <div className="w-full max-w-lg rounded-xl border border-gray-200 bg-white p-6 shadow-sm sm:p-8">
        <h1 className="mb-1 text-xl font-semibold text-gray-900">Upload a document</h1>
        <p className="mb-6 text-sm text-gray-600">PDF or Word (.docx), up to 20 MB.</p>

        {(state.status === "idle" || state.status === "rejected") && (
          <>
            <input
              ref={inputRef}
              type="file"
              accept={ALLOWED_EXTENSIONS.join(",")}
              className="hidden"
              onChange={(event) => {
                const file = event.target.files?.[0];
                event.target.value = "";
                if (file) void upload(file);
              }}
            />
            <button
              type="button"
              onClick={() => inputRef.current?.click()}
              onDragOver={(event) => {
                event.preventDefault();
                setIsDragging(true);
              }}
              onDragLeave={() => setIsDragging(false)}
              onDrop={(event) => {
                event.preventDefault();
                setIsDragging(false);
                const file = event.dataTransfer.files?.[0];
                if (file) void upload(file);
              }}
              className={`flex w-full flex-col items-center gap-3 rounded-lg border-2 border-dashed p-10 text-center text-sm text-gray-600 transition-colors ${
                isDragging ? "border-blue-500 bg-blue-50" : "border-gray-300 hover:border-gray-400"
              }`}
            >
              <svg aria-hidden="true" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" strokeWidth={1.5} stroke="currentColor" className="h-10 w-10 text-gray-400">
                <path strokeLinecap="round" strokeLinejoin="round" d="M3 16.5v2.25A2.25 2.25 0 0 0 5.25 21h13.5A2.25 2.25 0 0 0 21 18.75V16.5M16.5 7.5 12 3m0 0L7.5 7.5M12 3v13.5" />
              </svg>
              <span>
                <span className="font-medium text-blue-600">Choose a file</span> or drop it here
              </span>
            </button>
          </>
        )}

        {state.status !== "idle" && (
          <p title={state.file.name} className={`truncate text-sm font-medium text-gray-900 ${state.status === "rejected" ? "mt-4" : ""}`}>
            {state.file.name}
          </p>
        )}

        {state.status === "rejected" && (
          <p role="alert" className="mt-1 text-sm text-red-700">
            {state.message}
          </p>
        )}

        {state.status === "uploading" && (
          <div className="mt-3">
            <div
              role="progressbar"
              aria-label="Upload progress"
              aria-valuenow={state.progress}
              className="h-2 w-full overflow-hidden rounded-full bg-gray-200"
            >
              <div
                className="h-full rounded-full bg-blue-600 transition-all duration-150"
                style={{ width: `${state.progress}%` }}
              />
            </div>
            <p className="mt-1.5 text-xs text-gray-600">
              {state.progress < 100 ? `Uploading… ${state.progress}%` : "Saving…"}
            </p>
          </div>
        )}

        {state.status === "upload_failed" && (
          <div className="mt-3">
            <ErrorState title="Upload failed" message={state.message} onRetry={() => void upload(state.file)} />
            <button type="button" onClick={reset} className={`mt-3 ${SECONDARY_BUTTON}`}>
              Choose another file
            </button>
          </div>
        )}

        {state.status === "processing" && (
          <div role="status" className="mt-3 flex items-start gap-3 rounded-lg border border-blue-200 bg-blue-50 p-4">
            <div className="mt-0.5 h-4 w-4 shrink-0 animate-spin rounded-full border-2 border-blue-300 border-t-blue-600" />
            <div className="text-sm">
              <p className="font-medium text-blue-900">Processing</p>
              <p className="mt-0.5 text-blue-800">
                The file is uploaded. Making it searchable can take a minute or two. You can leave this page.
              </p>
            </div>
          </div>
        )}

        {state.status === "ready" && (
          <Result className="border-green-200 bg-green-50 text-green-900" title="Ready" documentId={state.documentId} onReset={reset}>
            You can now ask questions about this document. Only admins can see it until you share it.
          </Result>
        )}

        {state.status === "duplicate" && (
          <Result className="border-gray-200 bg-gray-50 text-gray-800" title="Already uploaded" documentId={state.documentId} onReset={reset}>
            This exact file was uploaded before, so it wasn&apos;t added again.
          </Result>
        )}

        {state.status === "processing_failed" && (
          <div className="mt-3">
            <ErrorState
              title="Uploaded, but it can't be searched yet"
              message={state.message}
              onRetry={() => void process(state.file, state.documentId)}
            />
            <button type="button" onClick={reset} className={`mt-3 ${SECONDARY_BUTTON}`}>
              Upload another
            </button>
          </div>
        )}
      </div>
    </main>
  );
}

interface ResultProps {
  className: string;
  title: string;
  documentId: string;
  onReset: () => void;
  children: ReactNode;
}

function Result({ className, title, documentId, onReset, children }: ResultProps) {
  return (
    <div className="mt-3">
      <div role="status" className={`rounded-lg border p-4 text-sm ${className}`}>
        <p className="font-medium">{title}</p>
        <p className="mt-0.5">{children}</p>
      </div>
      <div className="mt-4 flex flex-wrap gap-2">
        <Link href={`/chat?document=${encodeURIComponent(documentId)}`} className={PRIMARY_BUTTON}>
          Ask about this document
        </Link>
        <Link href="/documents" className={SECONDARY_BUTTON}>
          View documents
        </Link>
        <button type="button" onClick={onReset} className={SECONDARY_BUTTON}>
          Upload another
        </button>
      </div>
    </div>
  );
}
