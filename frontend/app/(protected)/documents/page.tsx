"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { ErrorState } from "../../components/ErrorState";
import { useToast } from "../../components/Toasts";
import { useAuth } from "../../context/AuthProvider";
import {
  deleteDocument,
  loadDocuments,
  syncKnowledgeBase,
  type DocumentStatus,
  type DocumentSummary,
} from "../../lib/documents";
import { formatDate } from "../../lib/format";
import { SharePanel } from "./SharePanel";
import { VersionsPanel } from "./VersionsPanel";

const REFRESH_MS = 5000;

type PanelName = "share" | "versions";

export default function DocumentsPage() {
  const { user } = useAuth();
  const isAdmin = user?.is_admin ?? false;
  const showToast = useToast();

  const [documents, setDocuments] = useState<DocumentSummary[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [canReplace, setCanReplace] = useState(false);
  const [openPanel, setOpenPanel] = useState<{ documentId: string; name: PanelName } | null>(null);
  const [deleting, setDeleting] = useState<DocumentSummary | null>(null);
  const [isSyncing, setIsSyncing] = useState(false);
  const [syncError, setSyncError] = useState<string | null>(null);

  // Only the newest request may update the list; an older one could bring back a deleted document.
  const latestRequestId = useRef(0);
  const load = useCallback(async () => {
    const requestId = ++latestRequestId.current;
    try {
      const data = await loadDocuments();
      if (latestRequestId.current !== requestId) return;
      setDocuments(data.documents);
      setCanReplace(data.can_replace ?? false);
      setLoadError(null);
    } catch (error) {
      if (latestRequestId.current === requestId) setLoadError((error as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // Follow documents that are being processed until they are ready or have failed.
  const isProcessing = documents?.some((document) => document.status === "processing") ?? false;
  useEffect(() => {
    if (!isProcessing) return;
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, REFRESH_MS);
    return () => clearInterval(timer);
  }, [isProcessing, load]);

  // Search only learns about new, shared and deleted documents from a sync, which can take minutes.
  const sync = useCallback(async () => {
    setIsSyncing(true);
    setSyncError(null);
    try {
      await syncKnowledgeBase();
    } catch (error) {
      setSyncError((error as Error).message);
    } finally {
      setIsSyncing(false);
      void load();
    }
  }, [load]);

  const handleDelete = async ({ document_id: documentId, filename }: DocumentSummary) => {
    await deleteDocument(documentId);
    showToast(`“${filename}” was deleted.`);
    setDocuments((prev) => prev && prev.filter((d) => d.document_id !== documentId));
    // Chat can't use the document any more; the sync only clears what is left in the search index.
    void sync();
  };

  const togglePanel = (documentId: string, name: PanelName) =>
    setOpenPanel((open) => (open?.documentId === documentId && open.name === name ? null : { documentId, name }));

  const query = search.trim().toLowerCase();
  const shown = documents?.filter((d) => d.filename.toLowerCase().includes(query)) ?? [];
  const hasDocuments = documents !== null && documents.length > 0;

  return (
    <main className="flex min-h-0 flex-1 flex-col items-center overflow-y-auto px-4 py-10 sm:px-6">
      <div className="w-full max-w-3xl">
        <div className="mb-6 flex items-start justify-between gap-4">
          <div>
            <h1 className="text-xl font-semibold text-gray-900">Documents</h1>
            <p className="mt-1 text-sm text-gray-600">
              {isAdmin ? "Everything uploaded to your workspace." : "Documents shared with you."}
            </p>
          </div>
          {isAdmin && hasDocuments && (
            <Link
              href="/upload"
              className="shrink-0 rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white shadow-sm transition-colors hover:bg-blue-700"
            >
              Upload
            </Link>
          )}
        </div>

        {loadError && (
          <div className="mb-4">
            <ErrorState
              title={documents === null ? "Couldn't load documents" : "Couldn't refresh the list"}
              message={loadError}
              onRetry={() => {
                setLoadError(null);
                void load();
              }}
            />
          </div>
        )}

        {syncError && (
          <div className="mb-4">
            <ErrorState
              title="Your change is saved, but search isn't up to date"
              message={syncError}
              onRetry={() => void sync()}
            />
          </div>
        )}

        {documents === null && !loadError && (
          <div role="status" aria-label="Loading documents" className="space-y-2">
            {[0, 1, 2].map((i) => (
              <div key={i} className="h-16 animate-pulse rounded-lg border border-gray-200 bg-gray-100" />
            ))}
          </div>
        )}

        {documents !== null && !hasDocuments && (
          <div className="rounded-lg border border-dashed border-gray-300 p-10 text-center">
            <p className="text-sm text-gray-600">
              {isAdmin ? "No documents uploaded yet." : "No documents have been shared with you yet. Ask your admin."}
            </p>
            {isAdmin && (
              <Link
                href="/upload"
                className="mt-4 inline-block rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white shadow-sm transition-colors hover:bg-blue-700"
              >
                Upload a document
              </Link>
            )}
          </div>
        )}

        {hasDocuments && (
          <>
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              aria-label="Search documents by name"
              placeholder="Search by name"
              className="mb-3 w-full rounded-lg border border-gray-300 bg-white px-3.5 py-2.5 text-sm text-gray-900 shadow-sm placeholder:text-gray-500 focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500"
            />
            {shown.length === 0 ? (
              <p role="status" className="py-8 text-center text-sm text-gray-600">
                No document name contains “{search.trim()}”.
              </p>
            ) : (
              <ul className="divide-y divide-gray-200 rounded-lg border border-gray-200 bg-white shadow-sm">
                {shown.map((doc) => (
                  <li key={doc.document_id} className="px-4 py-3">
                    <DocumentRow
                      document={doc}
                      isAdmin={isAdmin}
                      isSyncing={isSyncing}
                      canReplace={canReplace}
                      openPanel={openPanel?.documentId === doc.document_id ? openPanel.name : null}
                      onTogglePanel={(name) => togglePanel(doc.document_id, name)}
                      onDelete={() => setDeleting(doc)}
                      onRetry={() => void sync()}
                    />
                    {openPanel?.documentId === doc.document_id && openPanel.name === "share" && (
                      <SharePanel
                        documentId={doc.document_id}
                        onSaved={() => {
                          setOpenPanel(null);
                          showToast(`Sharing for “${doc.filename}” was saved.`);
                          void sync();
                        }}
                        onClose={() => setOpenPanel(null)}
                      />
                    )}
                    {openPanel?.documentId === doc.document_id && openPanel.name === "versions" && (
                      <VersionsPanel
                        documentId={doc.document_id}
                        onReplaced={(version) => {
                          setOpenPanel(null);
                          showToast(`“${doc.filename}” now has version ${version}.`);
                          void load();
                          void sync();
                        }}
                        onClose={() => setOpenPanel(null)}
                      />
                    )}
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </div>

      {deleting && (
        <ConfirmDialog
          title="Delete this document?"
          confirmLabel="Delete"
          busyLabel="Deleting…"
          onConfirm={() => handleDelete(deleting)}
          onClose={() => setDeleting(null)}
        >
          “{deleting.filename}” {(deleting.version ?? 1) > 1 && "and its earlier versions "}will be deleted for everyone in your workspace. New answers won&apos;t use it. This
          can&apos;t be undone.
        </ConfirmDialog>
      )}
    </main>
  );
}

const ROW_BUTTON =
  "rounded-md border border-gray-300 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 transition-colors hover:bg-gray-50 disabled:opacity-50";

interface DocumentRowProps {
  document: DocumentSummary;
  isAdmin: boolean;
  isSyncing: boolean;
  canReplace: boolean;
  openPanel: PanelName | null;
  onTogglePanel: (name: PanelName) => void;
  onDelete: () => void;
  onRetry: () => void;
}

function DocumentRow({
  document: doc,
  isAdmin,
  isSyncing,
  canReplace,
  openPanel,
  onTogglePanel,
  onDelete,
  onRetry,
}: DocumentRowProps) {
  // A running sync also picks up documents that failed before.
  const status = doc.status === "failed" && isSyncing ? "processing" : doc.status;
  const canAsk = status === "ready" || status === "uploaded";

  return (
    <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="min-w-0">
        <p title={doc.filename} className="truncate text-sm font-medium text-gray-900">
          {doc.filename}
        </p>
        <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-gray-600">
          <StatusBadge status={status} />
          <time dateTime={doc.upload_timestamp} title={new Date(doc.upload_timestamp).toLocaleString()}>
            {formatDate(doc.upload_timestamp)}
          </time>
          {(doc.version ?? 1) > 1 && <span>Version {doc.version}</span>}
        </div>
        {status === "failed" && (
          <p className="mt-1 text-xs text-red-700">
            This file can&apos;t be searched. {isAdmin ? "Try again, or upload it once more." : "Ask your admin to check it."}
          </p>
        )}
      </div>

      <div className="flex shrink-0 flex-wrap items-center gap-2">
        {canAsk && (
          <Link
            href={`/chat?document=${encodeURIComponent(doc.document_id)}`}
            aria-label={`Ask about ${doc.filename}`}
            className="rounded-md border border-blue-600 px-3 py-1.5 text-xs font-medium text-blue-700 transition-colors hover:bg-blue-50"
          >
            Ask about this document
          </Link>
        )}
        {isAdmin && (
          <>
            {status === "failed" && (
              <button type="button" onClick={onRetry} aria-label={`Try processing ${doc.filename} again`} className={ROW_BUTTON}>
                Try again
              </button>
            )}
            <button
              type="button"
              onClick={() => onTogglePanel("share")}
              aria-expanded={openPanel === "share"}
              aria-label={`Share ${doc.filename}`}
              className={ROW_BUTTON}
            >
              Share
            </button>
            {canReplace && (
              <button
                type="button"
                onClick={() => onTogglePanel("versions")}
                aria-expanded={openPanel === "versions"}
                aria-label={`Versions of ${doc.filename}`}
                className={ROW_BUTTON}
              >
                Versions
              </button>
            )}
            <button
              type="button"
              onClick={onDelete}
              aria-label={`Delete ${doc.filename}`}
              className={`${ROW_BUTTON} hover:border-red-300 hover:bg-red-50 hover:text-red-700`}
            >
              Delete
            </button>
          </>
        )}
      </div>
    </div>
  );
}

const STATUS_BADGES: Partial<Record<DocumentStatus, { label: string; className: string }>> = {
  ready: { label: "Ready", className: "bg-green-100 text-green-800" },
  processing: { label: "Processing", className: "bg-blue-100 text-blue-800" },
  failed: { label: "Failed", className: "bg-red-100 text-red-800" },
};

/** Nothing for "uploaded": the server couldn't tell whether the document can be searched. */
function StatusBadge({ status }: { status: DocumentStatus }) {
  const badge = STATUS_BADGES[status];
  if (!badge) return null;
  return <span className={`rounded-full px-2 py-0.5 font-medium ${badge.className}`}>{badge.label}</span>;
}
