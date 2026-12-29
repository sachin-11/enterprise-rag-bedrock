"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "../../context/AuthProvider";
import { DriveFolders } from "./DriveFolders";
import { ALLOWED_EXTENSIONS, fileHash, fileProblem, indexDocuments, uploadFile } from "../../lib/documents";

const PARALLEL_UPLOADS = 3;

type ItemState =
  | { status: "waiting" }
  | { status: "uploading"; progress: number }
  | { status: "uploaded" | "processing" | "ready"; documentId: string }
  | { status: "duplicate"; documentId?: string }
  | { status: "rejected" | "upload_failed"; message: string }
  | { status: "processing_failed"; documentId: string; message: string };

interface Item {
  id: number;
  file: File;
  state: ItemState;
}

const isFinished = ({ status }: ItemState) => status === "ready" || status === "duplicate" || status === "rejected";
const isUnsent = ({ status }: ItemState) => status === "waiting" || status === "uploading";

export default function UploadPage() {
  const { user } = useAuth();
  const router = useRouter();
  const [items, setItems] = useState<Item[]>([]);
  const [isDragging, setIsDragging] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const nextId = useRef(1);
  const queue = useRef<{ id: number; file: File }[]>([]);
  const uploading = useRef(0);
  // Uploaded files that no indexing job covers yet, as item ID -> document ID.
  const uploaded = useRef(new Map<number, string>());
  const seenHashes = useRef(new Set<string>());

  useEffect(() => {
    if (user && !user.is_admin) router.replace("/chat");
  }, [user, router]);

  const hasUnsent = items.some((item) => isUnsent(item.state));
  useEffect(() => {
    if (!hasUnsent) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [hasUnsent]);

  const update = useCallback((id: number, state: ItemState) => {
    setItems((prev) => prev.map((item) => (item.id === id ? { ...item, state } : item)));
  }, []);

  /** One job indexes every new file, and Bedrock runs only one job at a time. */
  const index = useCallback(
    async (batch: Map<number, string>) => {
      batch.forEach((documentId, id) => update(id, { status: "processing", documentId }));
      const itemIds = new Map(Array.from(batch, ([id, documentId]) => [documentId, id]));
      const problems = await indexDocuments(Array.from(batch.values()), (documentId) =>
        update(itemIds.get(documentId)!, { status: "ready", documentId }),
      );
      problems.forEach((message, documentId) =>
        update(itemIds.get(documentId)!, { status: "processing_failed", documentId, message }),
      );
    },
    [update],
  );

  const uploadOne = useCallback(
    async (id: number, file: File) => {
      update(id, { status: "uploading", progress: 0 });
      let hash: string | undefined;
      try {
        // The server finds earlier uploads, but not the same file sent twice at the same moment.
        const digest = await fileHash(file);
        if (seenHashes.current.has(digest)) {
          update(id, { status: "duplicate" });
          return;
        }
        hash = digest;
        seenHashes.current.add(digest);
        const response = await uploadFile(file, (progress) => update(id, { status: "uploading", progress }));
        if (response.duplicate) {
          update(id, { status: "duplicate", documentId: response.document_id });
        } else {
          uploaded.current.set(id, response.document_id);
          update(id, { status: "uploaded", documentId: response.document_id });
        }
      } catch (error) {
        if (hash) seenHashes.current.delete(hash);
        update(id, { status: "upload_failed", message: (error as Error).message });
      }
    },
    [update],
  );

  const startUploads = useCallback(() => {
    const worker = async () => {
      for (let next = queue.current.shift(); next; next = queue.current.shift()) await uploadOne(next.id, next.file);
      uploading.current -= 1;
      if (uploading.current === 0 && uploaded.current.size > 0) {
        const batch = uploaded.current;
        uploaded.current = new Map();
        void index(batch);
      }
    };
    const count = Math.min(PARALLEL_UPLOADS - uploading.current, queue.current.length);
    uploading.current += count; // before any worker runs, so none of them thinks it is the last
    for (let i = 0; i < count; i += 1) void worker();
  }, [index, uploadOne]);

  const addFiles = (files: File[]) => {
    const added = files.map((file): Item => {
      const problem = fileProblem(file);
      return { id: nextId.current++, file, state: problem ? { status: "rejected", message: problem } : { status: "waiting" } };
    });
    setItems((prev) => [...prev, ...added]);
    queue.current.push(...added.filter((item) => item.state.status === "waiting"));
    startUploads();
  };

  const retry = (item: Item) => {
    if (item.state.status === "processing_failed") {
      void index(new Map([[item.id, item.state.documentId]]));
      return;
    }
    update(item.id, { status: "waiting" });
    queue.current.push(item);
    startUploads();
  };

  const retryAllIndexing = () => {
    const failed = new Map<number, string>();
    for (const item of items) {
      if (item.state.status === "processing_failed") failed.set(item.id, item.state.documentId);
    }
    void index(failed);
  };

  if (!user?.is_admin) return null;

  const readyCount = items.filter((item) => item.state.status === "ready").length;
  const indexingFailures = items.filter((item) => item.state.status === "processing_failed").length;

  return (
    <main className="flex min-h-0 flex-1 flex-col items-center overflow-y-auto px-4 py-10 sm:px-6">
      <div className="w-full max-w-2xl rounded-xl border border-gray-200 bg-white p-6 shadow-sm sm:p-8">
        <h1 className="mb-1 text-xl font-semibold text-gray-900">Upload documents</h1>
        <p className="mb-6 text-sm text-gray-600">
          PDF, Word (.docx), Excel (.xlsx) or CSV, up to 20 MB each. Only admins can see a new document until you share
          it.
        </p>

        <input
          ref={inputRef}
          type="file"
          multiple
          accept={ALLOWED_EXTENSIONS.join(",")}
          className="hidden"
          onChange={(event) => {
            const files = Array.from(event.target.files ?? []);
            event.target.value = "";
            addFiles(files);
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
            addFiles(Array.from(event.dataTransfer.files));
          }}
          className={`flex w-full flex-col items-center gap-3 rounded-lg border-2 border-dashed text-center text-sm text-gray-600 transition-colors ${
            items.length > 0 ? "p-5" : "p-10"
          } ${isDragging ? "border-blue-500 bg-blue-50" : "border-gray-300 hover:border-gray-400"}`}
        >
          {items.length === 0 && (
            <svg aria-hidden="true" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" strokeWidth={1.5} stroke="currentColor" className="h-10 w-10 text-gray-400">
              <path strokeLinecap="round" strokeLinejoin="round" d="M3 16.5v2.25A2.25 2.25 0 0 0 5.25 21h13.5A2.25 2.25 0 0 0 21 18.75V16.5M16.5 7.5 12 3m0 0L7.5 7.5M12 3v13.5" />
            </svg>
          )}
          <span>
            <span className="font-medium text-blue-600">{items.length > 0 ? "Add more files" : "Choose files"}</span> or drop
            them here
          </span>
        </button>

        {items.length > 0 && (
          <>
            <div className="mt-6 flex flex-wrap items-center justify-between gap-2 text-sm">
              <p role="status" className="font-medium text-gray-900">
                {readyCount} of {items.length} ready
              </p>
              <div className="flex gap-4">
                {indexingFailures > 1 && (
                  <button type="button" onClick={retryAllIndexing} className="font-medium text-blue-600 hover:underline">
                    Try indexing again
                  </button>
                )}
                {items.some((item) => isFinished(item.state)) && (
                  <button
                    type="button"
                    onClick={() => setItems((prev) => prev.filter((item) => !isFinished(item.state)))}
                    className="font-medium text-gray-600 hover:underline"
                  >
                    Clear finished
                  </button>
                )}
                <Link href="/documents" className="font-medium text-blue-600 hover:underline">
                  View documents
                </Link>
              </div>
            </div>
            <ul className="mt-3 divide-y divide-gray-200 rounded-lg border border-gray-200">
              {items.map((item) => (
                <UploadRow key={item.id} item={item} onRetry={() => retry(item)} />
              ))}
            </ul>
            <p className="mt-3 text-xs text-gray-600">
              {hasUnsent
                ? "Keep this tab open until every file is uploaded."
                : items.some((item) => item.state.status === "processing") &&
                  "Making files searchable can take a few minutes. You can leave this page."}
            </p>
          </>
        )}
      </div>
      <DriveFolders />
    </main>
  );
}

const LABELS: Record<ItemState["status"], { text: string; className: string }> = {
  waiting: { text: "Waiting", className: "text-gray-600" },
  uploading: { text: "Uploading…", className: "text-blue-700" },
  uploaded: { text: "Uploaded", className: "text-blue-700" },
  processing: { text: "Processing…", className: "text-blue-700" },
  ready: { text: "Ready", className: "text-green-700" },
  duplicate: { text: "Already uploaded", className: "text-gray-600" },
  rejected: { text: "Not uploaded", className: "text-red-700" },
  upload_failed: { text: "Upload failed", className: "text-red-700" },
  processing_failed: { text: "Can't be searched yet", className: "text-red-700" },
};

function UploadRow({ item, onRetry }: { item: Item; onRetry: () => void }) {
  const { file, state } = item;
  const label = LABELS[state.status];
  const progress = state.status === "uploading" ? state.progress : null;
  const canRetry = state.status === "upload_failed" || state.status === "processing_failed";
  const askId = state.status === "ready" || state.status === "duplicate" ? state.documentId : undefined;

  return (
    <li className="px-4 py-3 text-sm">
      <div className="flex items-center gap-3">
        <span title={file.name} className="min-w-0 flex-1 truncate font-medium text-gray-900">
          {file.name}
        </span>
        <span className={`shrink-0 ${label.className}`}>
          {progress === null ? label.text : progress < 100 ? `Uploading… ${progress}%` : "Saving…"}
        </span>
        {canRetry && (
          <button type="button" onClick={onRetry} aria-label={`Try again: ${file.name}`} className="shrink-0 font-medium text-blue-600 hover:underline">
            Try again
          </button>
        )}
        {askId && (
          <Link
            href={`/chat?document=${encodeURIComponent(askId)}`}
            aria-label={`Ask about ${file.name}`}
            className="shrink-0 font-medium text-blue-600 hover:underline"
          >
            Ask
          </Link>
        )}
      </div>
      {progress !== null && (
        <div
          role="progressbar"
          aria-label={`Upload progress of ${file.name}`}
          aria-valuenow={progress}
          className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-gray-200"
        >
          <div className="h-full rounded-full bg-blue-600 transition-all duration-150" style={{ width: `${progress}%` }} />
        </div>
      )}
      {"message" in state && (
        <p role="alert" className="mt-1 text-red-700">
          {state.message}
        </p>
      )}
    </li>
  );
}
